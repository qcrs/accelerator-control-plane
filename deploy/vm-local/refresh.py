#!/usr/bin/env python3
"""Refresh only this VM's scoped CLI tokens when they approach expiry."""
import base64
import json
import time
from deploy import PLATFORM,credentials

path=PLATFORM/'credentials/demo-operator.json'
expires=0
if path.exists():
    token=json.loads(path.read_text())['users'][0]['user']['token'].split('.')[1]
    expires=json.loads(base64.urlsafe_b64decode(token+'='*(-len(token)%4))).get('exp',0)
if expires-time.time()<3600:credentials()
