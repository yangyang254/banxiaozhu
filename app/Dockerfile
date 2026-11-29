# Dockerfile —— 把项目打成一个镜像（Java 说的"一次构建，到处运行"，Python 也一样）

# 1. 基础镜像：官方精简版 Python 3.12
FROM python:3.12-slim

# 2. 工作目录（容器里的路径）
WORKDIR /app

# 3. 先装依赖（利用 Docker 缓存：只有 requirements.txt 变了才重装）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 4. 再拷代码
COPY . .

# 5. 数据库文件放数据卷，容器重建不丢数据
VOLUME ["/app/data"]
ENV BXZ_DB_DIR=/app/data

EXPOSE 8000

# 6. 启动命令
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
