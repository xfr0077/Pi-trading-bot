FROM docker.m.daocloud.io/python:3.12-slim

ENV PYTHONPATH=/app:/app/src
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/

CMD ["python", "-m", "src.obi_runner"]
