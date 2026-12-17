FROM mysql:8.4
COPY init.sql /docker-entrypoint-initdb.d/init.sql
COPY write.cnf /etc/mysql/conf.d/write.cnf
