install:
	pip install -r requirements.txt --break-system-packages
# 	LSP Servers
	npm install -g typescript-language-server typescript
	go install golang.org/x/tools/gopls@latest
	
setup:
	cp config/nginx.conf /etc/nginx/nginx.conf
	cp config/webserver.$(env).conf /etc/supervisor/conf.d/webserver.conf
	cp config/task_runner.$(env).conf /etc/supervisor/conf.d/task_runner.conf
	supervisorctl reread
	supervisorctl update
	supervisorctl restart all
	nginx -s reload
