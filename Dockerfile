# Railway真离线载体:Argos模型(en_zh+ja_en,构建时从官方argospm索引地址下载)+LibreTranslate兼容API
# 放仓库根目录Dockerfile;内存RSS实测约276MB(双模型),0.5GB上限内但紧,试用1GB更稳
FROM python:3.12-slim
ENV CARRIER=railway ARGOS_MODEL_DIR=/app/argos-models
WORKDIR /app
RUN pip install --no-cache-dir requests ctranslate2 sentencepiece
RUN python3 - <<'PY'
import io, os, urllib.request, zipfile
models = {
    'en_zh': 'https://argos-net.com/v1/translate-en_zh-1_9.argosmodel',
    'ja_en': 'https://argos-net.com/v1/translate-ja_en-1_1.argosmodel',
}
for pair, url in models.items():
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'})
    data = urllib.request.urlopen(req, timeout=300).read()
    dest = f'/app/argos-models/{pair}'
    os.makedirs(dest, exist_ok=True)
    zipfile.ZipFile(io.BytesIO(data)).extractall(dest)
    for root, dirs, _ in os.walk(dest):
        if 'stanza' in dirs:  # 不用stanza分句,删掉省体积
            import shutil; shutil.rmtree(os.path.join(root, 'stanza')); dirs.remove('stanza')
print('argos models ready')
PY
COPY server.py/server.py ./server.py
CMD ["sh", "-c", "python server.py"]
