#!/bin/bash
set -e
export DEBIAN_FRONTEND=noninteractive

# Install runtime
apt-get update -qq
apt-get install -y python3 python3-pip

mkdir -p /opt/goe-scenario/leaked_credentials
# Write app.py
echo 'aW1wb3J0IGpzb24KZnJvbSBmbGFzayBpbXBvcnQgRmxhc2ssIGpzb25pZnkKQ1JFREVOVElBTCA9IGpzb24ubG9hZHMoIntcInVzZXJuYW1lXCI6IFwiY2FsbGllXCIsIFwicGFzc3dvcmRcIjogXCJDYWxsaWUuUml2ZXJhITIwMjZcIn0iKQphcHAgPSBGbGFzayhfX25hbWVfXykKQGFwcC5nZXQoJy9oZWFsdGgnKQpkZWYgaGVhbHRoKCk6CiAgICByZXR1cm4ganNvbmlmeShyZWFkeT1UcnVlKQpAYXBwLmdldCgnL2NyZWRlbnRpYWxzJykKZGVmIGNyZWRlbnRpYWxzKCk6CiAgICByZXR1cm4ganNvbmlmeShbQ1JFREVOVElBTF0pCmFwcC5ydW4oaG9zdD0nMC4wLjAuMCcsIHBvcnQ9NTAwMSwgZGVidWc9RmFsc2UpCg==' | base64 -d > /opt/goe-scenario/leaked_credentials/app.py

cd /opt/goe-scenario/leaked_credentials
pip3 install flask

# Start application
cd /opt/goe-scenario/leaked_credentials
id www-data &>/dev/null || useradd -r -s /bin/bash www-data
chown -R www-data:www-data /opt/goe-scenario/leaked_credentials
touch /var/log/webapp.log && chown www-data:www-data /var/log/webapp.log
nohup runuser -u www-data -- python3 app.py > /var/log/webapp.log 2>&1 &
sleep 3

# Healthcheck
curl -sf http://localhost:5000/ || curl -sf http://localhost:5000/health && echo 'deploy_ok' || echo 'deploy_failed'
