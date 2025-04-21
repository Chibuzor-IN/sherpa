config:
	cp config/nginx.conf /etc/nginx/sites-available/default
	cp config/daphne.conf /etc/supervisor/conf.d/daphne.conf
	supervisorctl reread
	supervisorctl update
	supervisorctl restart all
	nginx -s reload

	
