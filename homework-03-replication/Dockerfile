FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt httpx==0.28.1
COPY app.py homework-02-indexes/data.py homework-03-replication/bench.py ./
