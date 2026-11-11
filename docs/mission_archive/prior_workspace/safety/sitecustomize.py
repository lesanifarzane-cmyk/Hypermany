import socket

def deny(*args, **kwargs):
    raise OSError('network disabled for isolated baseline tests')
socket.socket.connect = deny
socket.socket.connect_ex = deny
socket.create_connection = deny
