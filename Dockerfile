FROM docker.m.daocloud.io/library/python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
WORKDIR /app
COPY main.py .
VOLUME ["/data"]
EXPOSE 3200
CMD ["python3", "main.py"]
