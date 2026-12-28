FROM python:3.13-alpine
COPY plexhelper_server.py /app/plexhelper_server.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "/app/plexhelper_server.py"]
