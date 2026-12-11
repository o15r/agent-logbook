FROM python:3.12-slim
WORKDIR /srv
COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/logbook ./logbook
# The hook script is offered for download at /static/hook/logbook_hook.py
COPY hooks/logbook_hook.py ./logbook/static/hook/logbook_hook.py
RUN useradd --uid 10001 --no-create-home app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
# Behind a reverse proxy (Caddy, nginx, Traefik): trust its forwarded headers.
CMD ["uvicorn", "logbook.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
