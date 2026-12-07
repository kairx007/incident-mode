FROM python:3.12-slim
WORKDIR /srv
COPY app ./app
RUN useradd --system --uid 10001 controller && install -d -o controller /data
USER controller
ENV PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]
CMD ["python", "-m", "app.server"]
