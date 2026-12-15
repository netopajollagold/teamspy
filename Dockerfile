FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir 'psycopg[binary,pool]>=3.2,<4' 'Pillow==12.3.0'
COPY bid_monitor.py app.py storage.py instagram_monitor.py index.html tv.html catalogo.json ./
ENV HOST=0.0.0.0 PORT=8080 RADAR_DB=/data/radar.db PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python","app.py"]
