FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir "influxdb-client>=1.40.0"

COPY producer.py .

CMD ["python", "-u", "producer.py"]
