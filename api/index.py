import base64, json, os, sys
os.environ['CARRIER'] = 'vercel'
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'server.py'))
from server import Handler, translate, ocr_image
from urllib.parse import parse_qs

def app(environ, start_response):
    path = environ.get('PATH_INFO', '/')
    method = environ.get('REQUEST_METHOD', 'GET')
    q = {k: v[0] for k, v in parse_qs(environ.get('QUERY_STRING', '')).items()}
    def send(code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        start_response(f'{code} OK', [('Content-Type', 'application/json; charset=utf-8'), ('Access-Control-Allow-Origin', '*'), ('Content-Length', str(len(body)))])
        return [body]
    try:
        if path in ('/', '/health'):
            return send(200, {'ok': True, 'service': 'manga-translate', 'carrier': 'vercel', 'endpoints': ['/health', '/translate', '/ocr']})
        if path == '/translate':
            if method == 'GET':
                data = q
            else:
                length = int(environ.get('CONTENT_LENGTH') or 0)
                data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            if not data.get('text'):
                return send(400, {'ok': False, 'error': 'text required'})
            return send(200, translate(data['text'], data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'google')))
        if path == '/ocr' and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            raw = environ['wsgi.input'].read(length) if length else b''
            try:
                data = json.loads(raw or b'{}')
            except Exception:
                data = {}
            img = base64.b64decode(data['image_base64']) if data.get('image_base64') else raw
            return send(200, ocr_image(img))
        return send(404, {'ok': False, 'error': 'not found'})
    except RuntimeError as e:
        return send(503, {'ok': False, 'error': str(e)})
    except Exception as e:
        return send(500, {'ok': False, 'error': str(e)})

handler = Handler
