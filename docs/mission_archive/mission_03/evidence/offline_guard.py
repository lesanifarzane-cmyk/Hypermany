"""Test harness: block outbound TCP/DNS; local loopback allowed for test servers."""
import socket, ipaddress
_orig_connect=socket.socket.connect
_orig_connect_ex=socket.socket.connect_ex
_orig_gai=socket.getaddrinfo

def allowed(address):
 if isinstance(address,str):return True # Unix domain socket
 if not isinstance(address,tuple) or not address:return False
 host=address[0]
 if host in ('localhost','127.0.0.1','::1'):return True
 try:return ipaddress.ip_address(host).is_loopback
 except ValueError:return False

def connect(self,address):
 if not allowed(address):raise OSError('audit02 offline guard: outbound connections denied')
 return _orig_connect(self,address)
def connect_ex(self,address):
 if not allowed(address):raise OSError('audit02 offline guard: outbound connections denied')
 return _orig_connect_ex(self,address)
def gai(host,*a,**kw):
 if host is not None and not allowed((host,0)):raise OSError('audit02 offline guard: external DNS denied')
 return _orig_gai(host,*a,**kw)
socket.socket.connect=connect; socket.socket.connect_ex=connect_ex; socket.getaddrinfo=gai
