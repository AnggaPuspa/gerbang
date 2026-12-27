FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /state /data/drive && chown 1000:1000 /state /data/drive
USER 1000:1000
ENTRYPOINT ["python", "-m", "app.main"]
