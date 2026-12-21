FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN python scripts/download_dataset.py
EXPOSE 8000
CMD ["sh","-c","exec uvicorn twiggy.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
