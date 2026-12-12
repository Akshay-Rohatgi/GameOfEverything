"""Resolve shared values once, then render registered deterministic components."""

from __future__ import annotations

import base64
import copy
import json
import secrets
import shlex
import string
from typing import Callable

from goe.models.artifacts import BuildArtifact
from goe.models.system import ServiceSpec
from goe.scenario.models import (
    CRON_JOB_PATH, CRON_SCRIPT_PATH, ROOT_PROOF_DIRECTORY, ROOT_PROOF_PATH, BuildPlan,
    ComponentArtifact, DerivedValue, GeneratedValue, LiteralValue, ScenarioSpec,
)
from goe.scenario.transforms import (
    Credential, DERIVATIONS, PasswordRule, format_passwords, parse_staff,
)


def resolve_inputs(spec: ScenarioSpec, plan: BuildPlan, recorded: dict | None = None) -> BuildPlan:
    """Replay never calls generators; derived recordings must still be consistent."""
    values = {v.id: v for v in spec.values}
    if recorded is not None and set(recorded) != set(values):
        raise ValueError("recorded construction inputs do not match scenario values")
    resolved = {}
    for ref in plan.value_order:
        value = values[ref]
        if isinstance(value, LiteralValue):
            result = copy.deepcopy(value.value)
        elif isinstance(value, GeneratedValue):
            result = (recorded[ref] if recorded is not None else
                      "".join(secrets.choice(string.ascii_letters + string.digits)
                              for _ in range(value.length)))
            if (not isinstance(result, str) or len(result) != value.length
                    or any(c not in string.ascii_letters + string.digits for c in result)):
                raise ValueError(f"invalid recorded generated token: {ref}")
        elif isinstance(value, DerivedValue):
            result = DERIVATIONS[value.transform]({k: resolved[v] for k, v in value.inputs.items()})
        else:
            raise ValueError(f"unsupported shared value: {ref}")
        if recorded is not None and result != recorded[ref]:
            raise ValueError(f"recorded construction value is inconsistent: {ref}")
        resolved[ref] = result
    return plan.model_copy(update={"resolved_inputs": resolved})


def _script_artifact(component, source: str) -> BuildArtifact:
    return BuildArtifact(source_files={"setup.sh": source}, primary_source="setup.sh",
                         app_dir=f"/opt/goe-scenario/{component.id}")


def _render_script(artifact: BuildArtifact) -> str:
    lines = ["#!/bin/bash", "set -euo pipefail", "export DEBIAN_FRONTEND=noninteractive",
             f"install -d -m 700 {shlex.quote(artifact.app_dir)}"]
    for name, content in artifact.source_files.items():
        dest = shlex.quote(f"{artifact.app_dir}/{name}")
        encoded = base64.b64encode(content.encode()).decode()
        lines.extend([f"printf '%s' '{encoded}' | base64 -d > {dest}", f"chmod 700 {dest}"])
    lines.append(f"bash {shlex.quote(artifact.app_dir + '/' + artifact.primary_source)}")
    return "\n".join(lines) + "\n"


def build_components(spec: ScenarioSpec, plan: BuildPlan,
                     atom_builder: Callable | None = None) -> list[ComponentArtifact]:
    """Render every component. ``atom_builder(spec, component, inputs)`` builds
    atom-backed components (default: the LLM construction crew)."""
    from goe.distros import get_profile
    from goe.runtimes.registry import get_registry as runtimes
    from goe.services.registry import get_registry as services

    components = {c.id: c for c in spec.components}
    objects = {o.id: o for o in spec.objects}
    result = []
    for task in plan.tasks:
        component = components[task.component]
        inputs = {k: plan.resolved_inputs[v] for k, v in component.consumes.items()}
        if component.template == "staff_portal":
            rule = PasswordRule.model_validate(inputs["rule"]).model_dump()
            staff = [r.model_dump() for r in parse_staff(inputs["staff"])]
            # Check that every published record can be formatted, without storing
            # any formatted credentials in the portal.
            format_passwords(rule, staff)
            source = (
                "import json\nfrom flask import Flask, jsonify\n"
                f"RULE = json.loads({json.dumps(json.dumps(rule))})\n"
                f"STAFF = json.loads({json.dumps(json.dumps(staff))})\n"
                "app = Flask(__name__)\n"
                "@app.get('/')\ndef index():\n"
                "    return jsonify(policy='/policy', directory='/directory')\n"
                "@app.get('/health')\ndef health():\n    return jsonify(ready=True)\n"
                "@app.get('/policy')\ndef policy():\n    return jsonify(RULE)\n"
                "@app.get('/directory')\ndef directory():\n    return jsonify(STAFF)\n"
                f"app.run(host='0.0.0.0', port={component.port}, debug=False)\n"
            )
            artifact = BuildArtifact(source_files={"app.py": source}, primary_source="app.py",
                                     port=component.port, app_dir=f"/opt/goe-scenario/{component.id}")
            script = runtimes().deploy("flask", artifact)
            readiness = f"curl --max-time 5 -fsS http://localhost:{component.port}/health"
        elif component.template == "credential_document":
            credential = Credential(username=inputs["username"], password=inputs["password"])
            source = (
                "import json\nfrom flask import Flask, jsonify\n"
                f"CREDENTIAL = json.loads({json.dumps(json.dumps(credential.model_dump()))})\n"
                "app = Flask(__name__)\n"
                "@app.get('/health')\ndef health():\n    return jsonify(ready=True)\n"
                "@app.get('/credentials')\ndef credentials():\n    return jsonify([CREDENTIAL])\n"
                f"app.run(host='0.0.0.0', port={component.port}, debug=False)\n"
            )
            artifact = BuildArtifact(source_files={"app.py": source}, primary_source="app.py",
                                     port=component.port, app_dir=f"/opt/goe-scenario/{component.id}")
            script = runtimes().deploy("flask", artifact)
            readiness = f"curl --max-time 5 -fsS http://localhost:{component.port}/health"
        elif component.template == "account_setup":
            credential = Credential(username=inputs["username"], password=inputs["password"])
            principal = objects[component.owns["account"]].scope.principal
            if credential.username != principal:
                raise ValueError("resolved username does not match account scope")
            line = shlex.quote(f"{credential.username}:{credential.password}")
            source = (f"set -euo pipefail\n"
                      f"useradd -m -s /bin/bash {shlex.quote(credential.username)}\n"
                      f"printf '%s\\n' {line} | chpasswd\n")
            artifact = _script_artifact(component, source)
            script = _render_script(artifact)
            readiness = f"test \"$(id -un {shlex.quote(credential.username)})\" = {shlex.quote(principal)}"
        elif component.template == "ssh_configuration":
            principals = [objects[ref].scope.principal for ref in component.depends_on
                          if objects[ref].kind == "account"]
            source = services().deploy_all(
                [ServiceSpec(id="openssh", config={"password_auth": "yes", "permit_root_login": "no"})],
                profile=get_profile(spec.system_by_id(component.system).os),
            )
            # A first drop-in makes the intended auth settings explicit, even
            # when a distro image has a later cloud-init override.
            settings = "PasswordAuthentication yes\nPermitRootLogin no\nAllowUsers " + " ".join(principals) + "\n"
            encoded = base64.b64encode(settings.encode()).decode()
            source = (
                "set -euo pipefail\n"
                "mkdir -p /etc/ssh/sshd_config.d\n"
                f"printf '%s' '{encoded}' | base64 -d > /etc/ssh/sshd_config.d/00-goe-scenario.conf\n"
                + source
            )
            artifact = _script_artifact(component, source)
            script = _render_script(artifact)
            readiness = (
                "/usr/sbin/sshd -t && nc -z localhost 22 && "
                "test \"$(/usr/sbin/sshd -T | awk '$1 == \"passwordauthentication\" {print $2}')\" = yes"
            )
        elif component.template == "writable_cron":
            # The deliberate misconfiguration: a real root cron job runs, every
            # minute, a maintenance script owned (and so writable) by the
            # unprivileged account. The proof directory stays root-owned and
            # unwritable by that account, which is what makes a proof file in
            # it evidence of root execution rather than of file writing.
            principal = objects[component.depends_on[0]].scope.principal
            schedule = f"* * * * * root /bin/sh {CRON_SCRIPT_PATH}"
            source = (
                "set -euo pipefail\n"
                "export DEBIAN_FRONTEND=noninteractive\n"
                "apt-get update\n"
                "apt-get install -y --no-install-recommends cron procps\n"
                f"install -d -o root -g root -m 755 {ROOT_PROOF_DIRECTORY}\n"
                f"rm -f {ROOT_PROOF_PATH} {ROOT_PROOF_PATH}.tmp\n"
                f"printf '%s\\n' '#!/bin/sh' 'exit 0' > {CRON_SCRIPT_PATH}\n"
                f"chown {shlex.quote(principal)}:root {CRON_SCRIPT_PATH}\n"
                f"chmod 755 {CRON_SCRIPT_PATH}\n"
                # /etc/cron.d entries need the user field, root ownership, no
                # group/other write, and a trailing newline or cron ignores them.
                f"printf '%s\\n' {shlex.quote(schedule)} > {CRON_JOB_PATH}\n"
                f"chown root:root {CRON_JOB_PATH}\n"
                f"chmod 644 {CRON_JOB_PATH}\n"
                "pgrep -x cron >/dev/null || /usr/sbin/cron\n"
            )
            artifact = _script_artifact(component, source)
            script = _render_script(artifact)
            readiness = (
                "pgrep -x cron >/dev/null"
                f" && grep -Fxq {shlex.quote(schedule)} {CRON_JOB_PATH}"
                f" && test \"$(stat -c '%U %a' {CRON_SCRIPT_PATH})\" = {shlex.quote(principal + ' 755')}"
                f" && test \"$(stat -c '%u %a' {CRON_JOB_PATH})\" = '0 644'"
                f" && test \"$(stat -c '%u %a' {ROOT_PROOF_DIRECTORY})\" = '0 755'"
                f" && test ! -e {ROOT_PROOF_PATH}"
            )
        elif component.template == "atom":
            # Built by the LLM construction crew once, at export; the package
            # records the result so replay needs no model calls.
            from goe.scenario.atom_builder import build_with_crew, component_artifact

            artifact = (atom_builder or build_with_crew)(spec, component, inputs)
            result.append(component_artifact(spec, component, artifact, inputs))
            continue
        else:
            raise ValueError(f"unsupported template: {component.template}")
        result.append(ComponentArtifact(component=component.id, system=component.system,
                                        artifact=artifact, deploy_script=script,
                                        readiness_command=readiness))
    return result
