"""Explicit reverse-proxy origin policy; loopback remains the default."""
import os
import re
from urllib.parse import urlsplit


class NetworkPolicy:
    def __init__(self,testing=False):
        self.hosts={'localhost','127.0.0.1'}|({'testserver'} if testing else set())
        for raw in os.environ.get('ZHOSS_ALLOWED_HOSTS','').split(','):
            host=raw.strip().lower()
            if not host:continue
            if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}',host):raise ValueError('ZHOSS_ALLOWED_HOSTS需精确主机名，不能使用通配符或URL。')
            self.hosts.add(host)
        self.origin=os.environ.get('ZHOSS_PUBLIC_ORIGIN','').rstrip('/')
        self.secure=False
        if self.origin:
            p=urlsplit(self.origin)
            if p.scheme!='https' or p.hostname not in self.hosts or p.username or p.password or p.query or p.fragment or p.path:
                raise ValueError('ZHOSS_PUBLIC_ORIGIN需HTTPS且主机已在显式白名单。')
            self.secure=True

    def origins(self,request):
        values={request.url.scheme+'://'+request.headers.get('host','')}
        if self.origin:values.add(self.origin)
        return values
