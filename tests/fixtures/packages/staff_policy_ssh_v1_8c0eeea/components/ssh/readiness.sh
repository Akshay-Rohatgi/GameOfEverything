/usr/sbin/sshd -t && nc -z localhost 22 && test "$(/usr/sbin/sshd -T | awk '$1 == "passwordauthentication" {print $2}')" = yes
