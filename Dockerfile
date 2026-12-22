FROM nousresearch/hermes-agent:v2026.8.3@sha256:16788311e2fa3035456bdc1bafb8ec2b1777db64ebf020af9bb7eb73c3712c9e

COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/hermes-railway-entrypoint
COPY --chmod=0755 merge-config.py /usr/local/bin/hermes-merge-config
COPY skills /usr/local/share/hermes-skills
COPY hermes-scripts /usr/local/share/hermes-scripts
COPY hermes-overlay.yaml /usr/local/share/hermes-overlay/hermes-overlay.yaml

ENV HERMES_HOME=/data/.hermes \
    HERMES_WRITE_SAFE_ROOT=/data/.hermes \
    HERMES_LAZY_INSTALL_TARGET=/data/.hermes/lazy-packages \
    HERMES_DASHBOARD=1 \
    HERMES_DASHBOARD_HOST=0.0.0.0 \
    HERMES_GATEWAY_BOOTSTRAP_STATE=running \
    HERMES_TIMEZONE=Europe/Berlin

ENTRYPOINT ["/usr/local/bin/hermes-railway-entrypoint"]
CMD ["gateway", "run"]
