FROM python:3.12-slim
WORKDIR /app
COPY app.py index.html tv.html ./
ENV HOST=0.0.0.0 PORT=8080 RADAR_DB=/data/radar.db PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python","app.py"]
