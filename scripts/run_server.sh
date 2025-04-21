#!/bin/bash
source /home/ubuntu/$1.env
SHERPA_ENVIRONMENT=$1 daphne -b 127.0.0.1 -p 8001 webserver.asgi:application
