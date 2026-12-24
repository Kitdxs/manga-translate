import base64, json, os, sys
os.environ['CARRIER'] = 'vercel'
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'server.py'))
from server import Handler, _JOBS, _job_submit, reader_asset, READER_TYPES, translate_batch, manga_translate, _ctx_prepare, _CONTEXT, AI_PROVIDERS, VISION_PROVIDERS, _CACHE, argos_available, libre_translate, libre_languages, libre_detect, openai_compat_translate, MAX_HTTP_BODY, VisionUnavailable, _vh_snapshot
from urllib.parse import parse_qs, urlparse

def app(environ, start_response):
    q = {k: v[0] for k, v in parse_qs(environ.get('QUERY_STRING', '')).items()}
    raw_path = environ.get('HTTP_X_VERCEL_ORIGINAL_PATH') or environ.get('REQUEST_URI') or environ.get('RAW_URI') or ''
    path = urlparse(raw_path).path if raw_path else ''
    if not path or path.startswith('/api/'):
        path = '/' + q.pop('path', '').strip('/') if q.get('path') else environ.get('PATH_INFO', '/')
    method = environ.get('REQUEST_METHOD', 'GET')
    if method == 'OPTIONS':
        start_response('200 OK', [('Access-Control-Allow-Origin', '*'), ('Access-Control-Allow-Headers', 'Content-Type'), ('Access-Control-Allow-Methods', 'GET,POST,OPTIONS'), ('Content-Length', '0')])
        return [b'']
    def send(code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        start_response(f'{code} OK', [('Content-Type', 'application/json; charset=utf-8'), ('Access-Control-Allow-Origin', '*'), ('Access-Control-Allow-Headers', 'Content-Type'), ('Access-Control-Allow-Methods', 'GET,POST,OPTIONS'), ('Content-Length', str(len(body)))])
        return [body]
    _clen = environ.get('CONTENT_LENGTH')
    if method == 'POST' and _clen:
        try:
            if int(_clen) > MAX_HTTP_BODY:
                return send(413, {'ok': False, 'error': 'request body too large'})
        except ValueError:
            return send(400, {'ok': False, 'error': 'invalid Content-Length'})
    try:
        if path.startswith('/reader'):
            name = path[len('/reader/'):] if path.startswith('/reader/') else ''
            name = name or 'index.html'
            body = reader_asset(name)
            if body is None: return send(404, {'ok': False, 'error': 'reader asset not found'})
            start_response('200 OK', [('Content-Type', READER_TYPES.get(name,'application/octet-stream')), ('Content-Length', str(len(body))), ('Cache-Control','public, max-age=300')])
            return [body]
        if path in ('/', '/health', '/api/index.py'):
            return send(200, {'ok': True, 'service': 'manga-translate', 'carrier': 'vercel', 'endpoints': ['/health', '/reader/', '/v1/translate', '/v1/preload', '/v1/jobs/{id}', '/translate', '/ocr', '/manga', '/libretranslate/translate', '/v1/chat/completions', '/v1/models'], 'pdfmath': 'openai-compat-shim', 'libre_features': ['alternatives', 'glossary', 'format-html'], 'ai': [p[0] for p in AI_PROVIDERS], 'smart': True, 'manga': True, 'vision': [p[0] for p in VISION_PROVIDERS], 'argos': argos_available(), 'libretranslate': True, 'cache': len(_CACHE), 'context_memory': True, 'version':'5.3.0', 'vision_health':_vh_snapshot(), 'context_storage': getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        if path in ('/v1/models', '/models'):
            return send(200, {'object': 'list', 'data': [{'id': 'xiaoman-smart', 'object': 'model', 'owned_by': 'xiaoman'}]})
        if path in ('/v1/chat/completions', '/chat/completions') and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            return send(200, openai_compat_translate(data))
        if path in ('/libretranslate/languages', '/languages'):
            return send(200, libre_languages())
        if path in ('/libretranslate/translate', '/libretranslate/detect', '/detect') and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            if path.endswith('/detect'):
                return send(200, libre_detect(data.get('q', '')))
            return send(200, libre_translate(data.get('q', ''), data.get('source', 'auto'), data.get('target', 'zh'), data.get('alternatives', 0), data.get('glossary'), data.get('format', 'text')))
        if path == '/translate':
            if method == 'GET':
                data = q
            else:
                length = int(environ.get('CONTENT_LENGTH') or 0)
                data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            if 'q' in data:
                return send(200, libre_translate(data['q'], data.get('source', 'auto'), data.get('target', 'zh'), data.get('alternatives', 0), data.get('glossary'), data.get('format', 'text')))
            texts = data.get('texts') or ([data['text']] if data.get('text') else None)
            if not texts:
                return send(400, {'ok': False, 'error': 'text/texts required'})
            _cp,_cm=_ctx_prepare(data.get('series_id'),data.get('chapter_id'),data.get('page_id'),data.get('page_index'),data.get('glossary'),data.get('context'))
            return send(200, translate_batch(texts, data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('engine', 'auto'), data.get('expert', '通用'), data.get('fine') in (True, '1', 'true'), _cp, _cm.get('fingerprint','')))
        if path in ('/ocr', '/manga') and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            raw = environ['wsgi.input'].read(length) if length else b''
            try:
                data = json.loads(raw or b'{}')
            except Exception:
                data = {}
            return send(200, manga_translate(data.get('image_b64') or data.get('image_base64'), data.get('image_url'), data.get('source', 'auto'), data.get('target', 'zh-CN'), data.get('series_id'), data.get('chapter_id'), data.get('page_id'), data.get('page_index'), data.get('glossary'), data.get('context')))
        if path == '/v1/translate' and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            return send(202, {'job_id': _job_submit(data), 'status': 'queued', 'progress': 0})
        if path == '/v1/preload' and method == 'POST':
            length = int(environ.get('CONTENT_LENGTH') or 0)
            data = json.loads(environ['wsgi.input'].read(length) or b'{}')
            return send(202, {'job_ids': [_job_submit(pg) for pg in (data.get('pages') or [])[:20]], 'status': 'queued'})
        if path.startswith('/v1/jobs/'):
            parts = path[len('/v1/jobs/'):].split('/'); j = _JOBS.get(parts[0])
            if not j: return send(404, {'ok': False, 'error': 'job not found'})
            if len(parts) > 1 and parts[1] == 'result':
                return send(200, j.get('result') or {'job_id': parts[0], 'status': j['status'], 'progress': j['progress']})
            return send(200, {'job_id': parts[0], 'status': j['status'], 'progress': j['progress'], 'error': j.get('error')})
        if path.startswith('/v1/glossary/'):
            sid=path[len('/v1/glossary/'):]
            if method=='POST':
                length=int(environ.get('CONTENT_LENGTH') or 0); data=json.loads(environ['wsgi.input'].read(length) or b'{}')
                return send(200, {'ok':True,'series_id':sid,'glossary':_CONTEXT.put_glossary(sid,data.get('glossary') or data),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
            return send(200, {'ok':True,'series_id':sid,'glossary':_CONTEXT.get_glossary(sid),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        if path.startswith('/v1/context/'):
            parts=path[len('/v1/context/'):].split('/',1)
            if method=='POST':
                length=int(environ.get('CONTENT_LENGTH') or 0); data=json.loads(environ['wsgi.input'].read(length) or b'{}')
                if isinstance(data.get('glossary'),dict): _CONTEXT.put_glossary(parts[0],data['glossary'])
                return send(200, {'ok':True,'chapter':_CONTEXT.put_chapter(parts[0],parts[1] if len(parts)>1 else '',data.get('relations'),data.get('style'),data.get('summary')),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
            return send(200, {'ok':True,'chapter':_CONTEXT.get_chapter(parts[0],parts[1] if len(parts)>1 else ''),'storage':getattr(_CONTEXT,'path','/tmp/xiaoman-context-memory.json')})
        return send(404, {'ok': False, 'error': 'not found', 'path': path})
    except VisionUnavailable as e:
        return send(503, {'ok': False, 'error': str(e), 'retry_after': e.retry_after, 'vision_unavailable': True, 'detail': e.detail})
    except RuntimeError as e:
        return send(503, {'ok': False, 'error': str(e)})
    except Exception as e:
        return send(500, {'ok': False, 'error': str(e)})

handler = Handler
