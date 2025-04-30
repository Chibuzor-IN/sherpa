#!/bin/bash
source /home/ubuntu/.bashrc
source /home/ubuntu/$1.env
SHERPA_ENVIRONMENT=$1 BACKGROUND_TASKS_QUEUE=default /home/ubuntu/env/bin/python manage.py process_tasks --queue=default
