import base64, json, os
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import requests

CARRIER = os.environ.get('CARRIER', 'local')

def translate_google(text, source='auto', target='zh-CN'):
    r = requests.get('https://translate.googleapis.com/translate_a/single', params={'client': 'gtx', 'sl': source, 'tl': target, 'dt': 't', 'q': text}, timeout=30)
    r.raise_for_status()
    data = r.json()
    return ''.join(seg[0] for seg in data[0] if seg and seg[0])

def translate_mymemory(text, source='ja', target='zh-CN'):
    src = 'ja' if source in ('auto', '') else source
    r = requests.get('https://api.mymemory.translated.net/get', params={'q': text, 'langpair': f'{src}|{target}'}, timeout=30)
    r.raise_for_status()
    return r.json()['responseData']['translatedText']

def translate(text, source='auto', target='zh-CN', engine='google'):
    engines = ['google', 'mymemory'] if engine in ('auto', '') else [engine]
    errors = []
    for name in engines:
        try:
            fn = translate_google if name == 'google' else translate_mymemory
            return {'translated': fn(text, source, target), 'engine': name, 'source': source, 'target': target}
        except Exception as e:
            errors.append(f'{name}: {e}')
    raise RuntimeError('; '.join(errors))

def ocr_image(raw):
    try:
        import numpy as np
        import cv2
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e:
        raise RuntimeError(f'OCR dependencies unavailable on this carrier: {e}')
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError('invalid image')
    result, _ = RapidOCR()(img)
    lines = [{'box': [[float(x), float(y)] for x, y in box], 'text': text, 'score': float(score)} for box, text, score in (result or [])]
    return {'lines': lines, 'text': '\n'.join(x['text'] for x in lines)}

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
        self.end_headers()
        self.wfile.write(body)
    def do_OPTIONS(self):
        self._send(200, {'ok': True})
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ('/', '/health'):
            self._send(200, {'ok': True, 'service': 'manga-translate', 'carrier': CARRIER, 'endpoints': ['/health', '/translate', '/ocr']})
        elif u.path == '/translate' and q.get('text'):
            try:
                self._send(200, translate(q['text'], q.get('source', 'auto'), q.get('target', 'zh-CN'), q.get('engine', 'google')))
            except Exception as e:
                self._send(502, {'ok': False, 'error': str(e)})
        else:
            self._send(404, {'ok': False, 'error': 'not found'})
    def do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            data = json.loads(raw or b'{}')
        except Exception:
            data = {}
        try:
            if u.path == '/translate':
                if not data.get('text'):
                    self._send(400, {'ok': False, 'error': 'text required'}); return
                self._send(200, translate(data['text'], data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'google')))
            elif u.path == '/ocr':
                img = base64.b64decode(data['image_base64']) if data.get('image_base64') else raw
                result = ocr_image(img)
                if data.get('translate'):
                    result['translation'] = translate(result['text'], data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'google')) if result['text'] else None
                self._send(200, result)
            else:
                self._send(404, {'ok': False, 'error': 'not found'})
        except RuntimeError as e:
            self._send(503, {'ok': False, 'error': str(e)})
        except Exception as e:
            self._send(500, {'ok': False, 'error': str(e)})
    def log_message(self, *args):
        pass

if __name__ == '__main__':
    from http.server import HTTPServer
    HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8000'))), Handler).serve_forever()
