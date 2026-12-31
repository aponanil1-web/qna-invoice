FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "psycopg[binary]>=3.2"
COPY server.py catalog_seed.json .
COPY assets ./assets
ENV PORT=8088
EXPOSE 8088
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8088/healthz')"
CMD ["python", "server.py"]
