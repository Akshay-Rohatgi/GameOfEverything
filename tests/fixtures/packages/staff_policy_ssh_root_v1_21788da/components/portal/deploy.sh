#!/bin/bash
set -e
export DEBIAN_FRONTEND=noninteractive

# Install runtime
apt-get update -qq
apt-get install -y python3 python3-pip

mkdir -p /opt/goe-scenario/portal
# Write app.py
echo 'aW1wb3J0IGpzb24KZnJvbSBmbGFzayBpbXBvcnQgRmxhc2ssIGpzb25pZnkKUlVMRSA9IGpzb24ubG9hZHMoIntcImZvcm1hdFwiOiBcIntmaXJzdF9uYW1lfS57bGFzdF9uYW1lfXtzdWZmaXh9XCIsIFwicGFyYW1ldGVyc1wiOiB7XCJzdWZmaXhcIjogXCIhMjAyNlwifX0iKQpTVEFGRiA9IGpzb24ubG9hZHMoIlt7XCJ1c2VybmFtZVwiOiBcImNhbGxpZVwiLCBcImF0dHJpYnV0ZXNcIjoge1wiZmlyc3RfbmFtZVwiOiBcIkNhbGxpZVwiLCBcImxhc3RfbmFtZVwiOiBcIlJpdmVyYVwifX0sIHtcInVzZXJuYW1lXCI6IFwiamFtaWVcIiwgXCJhdHRyaWJ1dGVzXCI6IHtcImZpcnN0X25hbWVcIjogXCJKYW1pZVwiLCBcImxhc3RfbmFtZVwiOiBcIkNoZW5cIn19XSIpCmFwcCA9IEZsYXNrKF9fbmFtZV9fKQpAYXBwLmdldCgnLycpCmRlZiBpbmRleCgpOgogICAgcmV0dXJuIGpzb25pZnkocG9saWN5PScvcG9saWN5JywgZGlyZWN0b3J5PScvZGlyZWN0b3J5JykKQGFwcC5nZXQoJy9oZWFsdGgnKQpkZWYgaGVhbHRoKCk6CiAgICByZXR1cm4ganNvbmlmeShyZWFkeT1UcnVlKQpAYXBwLmdldCgnL3BvbGljeScpCmRlZiBwb2xpY3koKToKICAgIHJldHVybiBqc29uaWZ5KFJVTEUpCkBhcHAuZ2V0KCcvZGlyZWN0b3J5JykKZGVmIGRpcmVjdG9yeSgpOgogICAgcmV0dXJuIGpzb25pZnkoU1RBRkYpCmFwcC5ydW4oaG9zdD0nMC4wLjAuMCcsIHBvcnQ9NTAwMCwgZGVidWc9RmFsc2UpCg==' | base64 -d > /opt/goe-scenario/portal/app.py

cd /opt/goe-scenario/portal
pip3 install flask

# Start application
cd /opt/goe-scenario/portal
id www-data &>/dev/null || useradd -r -s /bin/bash www-data
chown -R www-data:www-data /opt/goe-scenario/portal
touch /var/log/webapp.log && chown www-data:www-data /var/log/webapp.log
nohup runuser -u www-data -- python3 app.py > /var/log/webapp.log 2>&1 &
sleep 3

# Healthcheck
curl -sf http://localhost:5000/ || curl -sf http://localhost:5000/health && echo 'deploy_ok' || echo 'deploy_failed'
