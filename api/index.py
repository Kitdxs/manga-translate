import base64, json, os, sys
os.environ['CARRIER'] = 'vercel'
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'server.py'))
from server import Handler, translate_batch, ocr_image, AI_PROVIDERS
from urllib.parse import parse_qs, urlparse
def app(environ, start_response):
    if environ.get('REQUEST_METHOD') == 'OPTIONS':
        start_response('200 OK', [('Access-Control-Allow-Origin', '*'), ('Access-Control-Allow-Headers', 'Content-Type'), ('Access-Control-Allow-Methods', 'GET,POST,OPTIONS'), ('Content-Length', '0')])
        return [b'']
    q = {k: v[0] for k, v in parse_qs(environ.get('QUERY_STRING', '')).items()}
    raw_path = environ.get('HTTP_X_VERCEL_ORIGINAL_PATH') or environ.get('REQUEST_URI') or environ.get('RAW_URI') or ''
    path = urlparse(raw_path).path if raw_path else ''
    if not path or path.startswith('/api/'): path = '/' + q.pop('path', '').strip('/') if q.get('path') else environ.get('PATH_INFO', '/')
    method = environ.get('REQUEST_METHOD', 'GET')
    def send(code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        start_response(f'{code} OK', [('Content-Type', 'application/json; charset=utf-8'), ('Access-Control-Allow-Origin', '*'), ('Access-Control-Allow-Headers', 'Content-Type'), ('Access-Control-Allow-Methods', 'GET,POST,OPTIONS'), ('Content-Length', str(len(body)))])
        return [body]
    try:
        if path in ('/', '/health', '/api/index.py'): return send(200, {'ok': True, 'service': 'manga-translate', 'carrier': 'vercel', 'endpoints': ['/health', '/translate', '/ocr'], 'ai': [p[0] for p in AI_PROVIDERS]})
        if path == '/translate':
            if method == 'GET': data = q
            else:
                length = int(environ.get('CONTENT_LENGTH') or 0); data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            texts = data.get('texts') or ([data['text']] if data.get('text') else None)
            if not texts: return send(400, {'ok': False, 'error': 'text/texts required'})
            return send(200, translate_batch(texts, data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'auto'), data.get('expert', '通用'), data.get('fine') in (True, '1', 'true')))
        if path == '/ocr' and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0); raw = environ['wsgi.input'].read(length) if length else b''
            try: data = json.loads(raw or b'{}')
            except Exception: data = {}
            img = base64.b64decode(data['image_base64']) if data.get('image_base64') else raw
            return send(200, ocr_image(img))
        return send(404, {'ok': False, 'error': 'not found', 'path': path})
    except RuntimeError as e: return send(503, {'ok': False, 'error': str(e)})
    except Exception as e: return send(500, {'ok': False, 'error': str(e)})
handler = Handler
