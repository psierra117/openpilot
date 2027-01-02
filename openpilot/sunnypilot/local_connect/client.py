"""
Talks to the local connect server. It has a certificate of its own, which is remembered when the device is paired. From then on
every connection is checked against it before anything is sent, so another device with the same address gets nothing.
The server knows the device by a random key that is only used here.
"""
import hashlib
import http.client
import ipaddress
import json
import os
import secrets
import ssl
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

PORT = 8448
TIMEOUT_S = 15
HASH_TIMEOUT_S = 300  # the server reads a whole file again before it confirms it
CHUNK = 1 << 20
SEARCH_TIMEOUT_S = 1.5
SEARCH_THREADS = 64
MAX_LINK_ANSWER = 1 << 20
MAX_HOSTS = 1024  # a larger network isn't searched


class ServerError(Exception):
  def __init__(self, status: int):
    super().__init__(f"server answered {status}")
    self.status = status


class WrongServer(Exception):
  pass


def parse_address(text: str) -> tuple[str, int] | None:
  """An IPv4 address of a home network, with or without a port"""
  host, _, port = text.strip().partition(":")
  try:
    ip = ipaddress.IPv4Address(host)
    number = int(port) if port else PORT
  except ValueError:
    return None
  if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or not 0 < number < 65536:
    return None
  return str(ip), number


def _routes(routes: str) -> list[tuple[int, int, bool]]:
  """Network, mask and whether it is the Wi-Fi's own one, not behind a gateway or a VPN. routes: /proc/net/route"""
  out = []
  for line in routes.splitlines()[1:]:
    fields = line.split()
    if len(fields) < 8:
      continue
    dest, gateway, mask = (int.from_bytes(bytes.fromhex(fields[i]), "little") for i in (1, 2, 7))  # as the CPU has them
    out.append((dest, mask, gateway == 0 and fields[0].startswith(("wl", "eth", "en"))))
  return out


def directly_connected(host: str, routes: str) -> bool:
  ip = int(ipaddress.IPv4Address(host))
  best = max(((mask, own) for dest, mask, own in _routes(routes) if ip & mask == dest), default=None)
  return best is not None and best[1]


def hosts_at_home(routes: str) -> list[str]:
  out = []
  for dest, mask, own in _routes(routes):
    network = ipaddress.IPv4Network((dest, mask.bit_count()))
    if own and network.is_private and not network.is_link_local and network.num_addresses <= MAX_HOSTS:
      out += [str(host) for host in network.hosts() if directly_connected(str(host), routes)]
  return sorted(set(out), key=ipaddress.IPv4Address)


def open_for_pairing(host: str, port: int = PORT) -> bool:
  """Asks without saying who we are. The certificate is compared later, with the code"""
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
  context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
  connection = http.client.HTTPSConnection(host, port, timeout=SEARCH_TIMEOUT_S, context=context)
  try:
    connection.request("GET", "/v1/hello")
    response = connection.getresponse()
    answer = json.loads(response.read(1000)) if response.status == 200 else None
    return isinstance(answer, dict) and answer.get("service") == "local-connect" and answer.get("pairing") is True
  except (OSError, ValueError, http.client.HTTPException):
    return False
  finally:
    connection.close()


def find_servers(routes: str, is_open=open_for_pairing) -> list[str]:
  """The servers in the home network on which somebody has just allowed pairing"""
  hosts = hosts_at_home(routes)
  with ThreadPoolExecutor(SEARCH_THREADS) as pool:
    return [host for host, found in zip(hosts, pool.map(is_open, hosts), strict=True) if found]


def new_pairing(address: str) -> dict:
  parsed = parse_address(address)
  if parsed is None:
    raise ValueError("not an address of a home network")
  host, port = parsed
  cert = ssl.get_server_certificate((host, port), timeout=TIMEOUT_S)
  return {"address": address, "cert": cert, "key": secrets.token_hex(32)}


def pairing_code(pairing: dict) -> str:
  """Shown on both sides. Differs if somebody sits in between"""
  digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairing["cert"]) + bytes.fromhex(pairing["key"])).digest()
  number = int.from_bytes(digest[:8], "big") % 10 ** 8
  return f"{number // 10000:04d} {number % 10000:04d}"


class Client:
  def __init__(self, pairing: dict):
    parsed = parse_address(pairing["address"])
    if parsed is None:
      raise ValueError("not an address of a home network")
    self._host, self._port = parsed
    self._key = pairing["key"]
    self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    self._context.check_hostname = False  # the certificate itself is checked
    self._context.load_verify_locations(cadata=pairing["cert"])
    self._connection: http.client.HTTPSConnection | None = None
    self._tells_progress = True

  def close(self) -> None:
    if self._connection is not None:
      self._connection.close()
      self._connection = None

  def _request(self, method: str, path: str, body=None, length: int = 0, max_answer: int = 65536, timeout: int | None = None) -> dict:
    if self._connection is None:
      self._connection = http.client.HTTPSConnection(self._host, self._port, timeout=TIMEOUT_S, context=self._context)
    try:
      self._connection.request(method, path, body=body, headers={"Authorization": f"Bearer {self._key}", "Content-Length": str(length)})
      if self._connection.sock is not None:
        self._connection.sock.settimeout(timeout or (HASH_TIMEOUT_S if length else TIMEOUT_S))
      response = self._connection.getresponse()
      data = response.read(max_answer)
    except ssl.SSLCertVerificationError as e:
      self.close()
      raise WrongServer from e
    except (OSError, http.client.HTTPException):
      self.close()
      raise
    if response.status >= 300:
      self.close()  # the rest of a refused upload may still be on its way
      raise ServerError(response.status)
    answer = json.loads(data)
    if not isinstance(answer, dict):
      raise ServerError(response.status)
    return answer

  def pair(self) -> bool:
    """Asks to be let in. Returns whether somebody has confirmed it on the server"""
    return self._request("POST", "/v1/pair").get("confirmed") is True

  def bookmark(self, folder: str) -> None:
    """The server keeps this minute and the ones around it when it makes room"""
    self._request("POST", "/v1/bookmark?" + urlencode({"folder": folder}))

  def progress(self, files: int, size: int) -> None:
    """What is left to send, for the server's page. An older server doesn't know this and is only asked once"""
    if not self._tells_progress:
      return
    try:
      self._request("POST", "/v1/progress?" + urlencode({"files": files, "bytes": size}))
    except ServerError as e:
      if e.status not in (400, 404):
        raise
      self._tells_progress = False

  def link(self, message: dict) -> dict:
    """For local link: what the device says about itself, and what the server wants"""
    body = json.dumps(message).encode()
    return self._request("POST", "/v1/link", body, len(body), MAX_LINK_ANSWER, TIMEOUT_S)

  def fetch(self, path: str, target: str, size: int, sha256: str) -> None:
    """Downloads a file. Raises ValueError if it isn't the one that was announced"""
    if self._connection is None:
      self._connection = http.client.HTTPSConnection(self._host, self._port, timeout=TIMEOUT_S, context=self._context)
    try:
      self._connection.request("GET", path, headers={"Authorization": f"Bearer {self._key}"})
      response = self._connection.getresponse()
      if response.status != 200:
        self.close()
        raise ServerError(response.status)
      digest, got = hashlib.sha256(), 0
      with open(target, "wb") as f:
        while got <= size and (chunk := response.read(CHUNK)):
          digest.update(chunk)
          f.write(chunk)
          got += len(chunk)
        f.flush()
        os.fsync(f.fileno())
    except ssl.SSLCertVerificationError as e:
      self.close()
      raise WrongServer from e
    except (OSError, http.client.HTTPException):
      self.close()
      raise
    if got != size or digest.hexdigest() != sha256:
      self.close()
      raise ValueError("the file is broken")

  def upload(self, folder: str, name: str, path: str) -> None:
    """Returns once the server has the whole file and checked it"""
    with open(path, "rb") as f:
      size = os.fstat(f.fileno()).st_size
      digest = hashlib.sha256()
      left = size
      while left > 0 and (chunk := f.read(min(CHUNK, left))):
        digest.update(chunk)
        left -= len(chunk)
      query = {"folder": folder, "name": name, "size": size, "sha256": digest.hexdigest(), "mtime": int(os.fstat(f.fileno()).st_mtime)}
      have = self._request("GET", "/v1/file?" + urlencode(query))
      if have.get("complete") is True:
        return
      offset = have.get("offset")
      if not isinstance(offset, int) or not 0 <= offset <= size:
        offset = 0

      def rest():
        f.seek(offset)
        left = size - offset
        while left > 0 and (chunk := f.read(min(CHUNK, left))):
          left -= len(chunk)
          yield chunk

      answer = self._request("PUT", "/v1/file?" + urlencode({**query, "offset": offset}), rest(), size - offset)
      if answer.get("complete") is not True:
        raise ServerError(500)
