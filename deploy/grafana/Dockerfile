FROM prom/prometheus:v3.5.0
COPY prometheus.yml alerts.yml /etc/prometheus/
ENTRYPOINT ["/bin/sh", "-ec"]
CMD ["sed \"s/api:8080/${MUSTER_TARGET:?}/g\" /etc/prometheus/prometheus.yml > /tmp/prometheus.yml && cp /etc/prometheus/alerts.yml /tmp/alerts.yml && exec /bin/prometheus --config.file=/tmp/prometheus.yml --storage.tsdb.path=/prometheus"]
