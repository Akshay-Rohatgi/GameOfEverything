#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
install -d -m 700 /opt/goe-scenario/account
printf '%s' 'c2V0IC1ldW8gcGlwZWZhaWwKdXNlcmFkZCAtbSAtcyAvYmluL2Jhc2ggY2FsbGllCnByaW50ZiAnJXNcbicgJ2NhbGxpZTpDYWxsaWUuUml2ZXJhITIwMjYnIHwgY2hwYXNzd2QK' | base64 -d > /opt/goe-scenario/account/setup.sh
chmod 700 /opt/goe-scenario/account/setup.sh
bash /opt/goe-scenario/account/setup.sh
