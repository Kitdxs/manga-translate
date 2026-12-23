import os, sys
os.environ['CARRIER'] = 'vercel'
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from server import Handler
