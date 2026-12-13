FROM python:3.12-slim
WORKDIR /app
ENV TZ=Asia/Shanghai PYTHONUNBUFFERED=1 IPTV_HOST=0.0.0.0 IPTV_PORT=8099
COPY ikuai_client.py iptv_core.py server.py hls.min.js config.example.json fallback_sources.json ./
EXPOSE 8099
CMD ["python3", "/app/server.py"]
