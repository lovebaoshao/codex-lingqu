"""Retrieve public result images without forwarding TokenHub credentials."""
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection, RemoteDisconnected
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
from urllib.parse import quote, urlencode, urljoin, urlsplit

MAX_IMAGE_BYTES = 64 * 1024 * 1024
DOWNLOAD_TIMEOUT = 20
MAX_REDIRECTS = 3


FAKE_IP_RANGE = ip_network("198.18.0.0/15")
PUBLIC_DNS_HOST = "cloudflare-dns.com"
DNS_RESPONSE_LIMIT = 64 * 1024
WINDOWS_IMAGE_HOSTS = {
    "ark-acg-cn-beijing.tos-cn-beijing.volces.com",
    "beauty-1378942524.cos.ap-shanghai.myqcloud.com",
}


def is_public_address(address):
    ip = ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


def resolve_public_dns(host):
    """Resolve a public DNS name when the local proxy supplies only virtual IPs."""
    name = host.rstrip(".")
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}", name, re.I):
        raise ValueError("图片链接的主机名无法按公网域名核实。")
    if name.lower().endswith((".local", ".localhost", ".internal", ".test", ".invalid",
                              ".example", ".onion", ".home.arpa")):
        raise ValueError("图片链接指向非公网域名。")
    try:
        with closing(HTTPSConnection(PUBLIC_DNS_HOST, timeout=8)) as resolver:
            for query_type, record_type in (("A", 1), ("AAAA", 28)):
                query = urlencode({"name": name, "type": query_type})
                resolver.request("GET", "/dns-query?" + query, headers={"Accept": "application/dns-json"})
                with resolver.getresponse() as response:
                    raw = response.read(DNS_RESPONSE_LIMIT + 1)
                    if response.status != 200 or len(raw) > DNS_RESPONSE_LIMIT:
                        break
                result = json.loads(raw)
                if not isinstance(result, dict) or result.get("Status") != 0:
                    break
                addresses = [
                    row["data"] for row in result.get("Answer", [])
                    if isinstance(row, dict) and row.get("type") == record_type
                    and isinstance(row.get("data"), str)
                ]
                if addresses and all(is_public_address(address) for address in addresses):
                    return list(dict.fromkeys(addresses))
                if addresses:
                    break
    except (OSError, HTTPException, ValueError, TypeError):
        pass
    raise ValueError("本机 DNS 返回了代理虚拟 IP，公网 DNS 未能核实该图片域名。")


def public_addresses(host, port):
    addresses = list(dict.fromkeys(
        result[4][0] for result in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ))
    if not addresses:
        raise ValueError("无法解析图片链接的服务器地址。")
    if all(is_public_address(address) for address in addresses):
        return addresses
    if all(ip_address(address) in FAKE_IP_RANGE for address in addresses):
        return resolve_public_dns(host)
    raise ValueError("图片链接指向非公网地址。")


class ImageNetworkError(ValueError):
    """A transport failure rather than an HTTP status from the image host."""


def network_reason(error):
    if isinstance(error, ssl.SSLCertVerificationError):
        return "HTTPS 证书校验失败"
    if isinstance(error, ssl.SSLError):
        return "HTTPS 握手失败"
    if isinstance(error, TimeoutError):
        return "连接或读取超时"
    if isinstance(error, socket.gaierror):
        return "DNS 解析失败"
    if isinstance(error, (ConnectionResetError, RemoteDisconnected)):
        return "服务器中途关闭了连接"
    if isinstance(error, HTTPException):
        return "HTTP 响应不完整或格式无效"
    return "连接失败"


def request_image(host, port, path, secure, *, timeout=DOWNLOAD_TIMEOUT, max_addresses=4):
    try:
        addresses = public_addresses(host, port)
    except OSError as error:
        raise ImageNetworkError(f"{host}：{network_reason(error)}。") from None
    connection_type = HTTPSConnection if secure else HTTPConnection
    last_error = None
    for address in addresses[:max_addresses]:
        try:
            with closing(connection_type(host, port, timeout=timeout)) as connection:
                # Pin the checked address and preserve the original Host and TLS server name.
                connection.sock = socket.create_connection((address, port), timeout)
                if secure:
                    connection.sock = ssl.create_default_context().wrap_socket(
                        connection.sock, server_hostname=host
                    )
                connection.request("GET", path, headers={"Accept": "image/*"})
                with connection.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        return response.status, response.getheader("Location")
                    if response.status != 200:
                        raise ValueError(f"{host} 的图片下载返回 HTTP {response.status}。")
                    data = response.read(MAX_IMAGE_BYTES + 1)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise ValueError("图片超过下载大小上限。")
                    return response.status, data
        except (OSError, HTTPException) as error:
            last_error = error
    raise ImageNetworkError(f"{host}：{network_reason(last_error)}。") from None


def windows_download(url, host):
    """Use Windows TLS for known public CDN hosts without exposing signed URLs."""
    bundled = Path(sys.executable).resolve().parent.parent / "native" / "powershell" / "pwsh.exe"
    powershell = str(bundled) if bundled.is_file() else shutil.which("pwsh")
    if not powershell:
        raise ImageNetworkError("Windows HTTPS 客户端不可用。")
    try:
        public_addresses(host, 443)
        helper = Path(__file__).with_name("download_windows.ps1")
        process = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-File", str(helper)],
            input=json.dumps({"url": url}).encode("ascii"),
            capture_output=True, timeout=24, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        raise ImageNetworkError("Windows HTTPS 客户端连接或读取失败。") from None
    if process.returncode == 0 and 0 < len(process.stdout) <= MAX_IMAGE_BYTES:
        return process.stdout
    if process.returncode == 4:
        raise ValueError(f"{host} 的 HTTPS 证书校验失败。")
    status = re.fullmatch(rb"HTTP ([0-9]{3})", process.stderr.strip())
    if status and int(status[1]) >= 400:
        raise ValueError(f"{host} 的图片下载返回 HTTP {int(status[1])}。")
    raise ImageNetworkError("Windows HTTPS 客户端未能下载图片。")


def download_image(url, *, allow_http=False):
    schemes = ("http", "https") if allow_http else ("https",)
    for hop in range(MAX_REDIRECTS + 1):
        try:
            if any(ord(char) <= 32 or ord(char) == 127 for char in url):
                raise ValueError()
            parts = urlsplit(url)
            host = parts.hostname
            if parts.scheme not in schemes or not host or parts.username is not None or parts.password is not None:
                raise ValueError()
            host = host.encode("idna").decode("ascii")
            port = 443 if parts.scheme == "https" else 80
            if parts.port not in (None, port):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise ValueError("图片链接的协议、地址或端口不受支持。") from None
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        if not path.isascii():
            path = quote(path, safe="!$&'()*+,-./:;=?@_~%[]")
        native_error = None
        if os.name == "nt" and host in WINDOWS_IMAGE_HOSTS:
            secure_url = "https://" + host + path
            try:
                return windows_download(secure_url, host)
            except ImageNetworkError as error:
                native_error = error
        try:
            status, result = request_image(host, port, path, parts.scheme == "https")
        except ImageNetworkError as first:
            if parts.scheme != "http":
                if native_error:
                    raise ValueError(f"{native_error} 常规下载也失败。{first}") from None
                status, result = request_image(host, port, path, True, timeout=6, max_addresses=1)
            else:
                # Reuse the same image path over HTTPS when the HTTP transport fails.
                try:
                    status, result = request_image(host, 443, path, True)
                except ValueError as error:
                    raise ValueError(f"HTTP 下载失败（{first}）改用 HTTPS 也失败（{error}）") from None
                authority = f"[{host}]" if ":" in host else host
                url = parts._replace(scheme="https", netloc=authority).geturl()
        except UnicodeError:
            raise ValueError("图片链接包含无法发送的字符。") from None
        if status == 200:
            return result
        if not result or hop == MAX_REDIRECTS:
            raise ValueError("图片下载地址重定向过多或无效。")
        url = urljoin(url, result)
