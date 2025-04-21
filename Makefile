install:
	pip install -r requirements.txt --break-system-packages
	cd indexer/stack_graph && maturin develop
	
setup:
	cp config/nginx.conf /etc/nginx/conf.d/sherpa.conf
	cp config/daphne.$(env).conf /etc/supervisor/conf.d/daphne.conf
	supervisorctl reread
	supervisorctl update
	supervisorctl restart all
	nginx -s reload
