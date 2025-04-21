#!/bin/bash
source /home/ubuntu/$1.env
SHERPA_ENVIRONMENT=$1 daphne -e ssl:443:privateKey=key.pem:certKey=crt.pem -u /tmp/daphne.sock webserver.asgi:application
