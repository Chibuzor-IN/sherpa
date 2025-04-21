#!/bin/bash
source /home/ubuntu/$1.env
SHERPA_ENVIRONMENT=$1 daphne -e ssl:443:privateKey=/etc/letsencrypt/live/api.sherpa.chibuzor.dev/privkey.pem:certKey=/etc/letsencrypt/live/api.sherpa.chibuzor.dev/fullchain.pem -b 127.0.0.1 -p 8001 webserver.asgi:application
