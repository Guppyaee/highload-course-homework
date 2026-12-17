FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt httpx==0.28.1 matplotlib==3.10.1
COPY app.py homework-02-indexes/*.py homework-02-indexes/index.sql ./
