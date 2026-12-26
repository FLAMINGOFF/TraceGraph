FROM python:3.12-slim
WORKDIR /opt/tracegraph
COPY requirements*.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt -r requirements-enterprise.txt \
 && groupadd -g 10001 tg && useradd -u 10001 -g tg --no-create-home tg \
 && install -d -o tg -g tg -m 700 /cases /run/tracegraph
COPY tracegraph ./tracegraph
COPY LICENSE ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
EXPOSE 8443
ENTRYPOINT ["python","-B","-m","tracegraph.gateway"]
CMD ["serve","--host","0.0.0.0"]
