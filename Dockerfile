FROM python:3.12-slim
WORKDIR /app
COPY main.py /app/main.py
COPY night_watch/ /app/night_watch/
ENV PORT=8000
EXPOSE 8000
CMD ["python", "main.py"]
