FROM nginx:1.27-alpine

COPY app/static/index.html /usr/share/nginx/html/index.html
COPY nginx/default.conf /etc/nginx/conf.d/default.conf