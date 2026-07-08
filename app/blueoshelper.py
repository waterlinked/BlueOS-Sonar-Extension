import urllib.request

from loguru import logger


def request(url, timeout=1):
    """
    Sends a request to "url" and returns text result if successful, None otherwise.

    timeout is the per-operation socket deadline in seconds. It defaults to 1 so
    discovery probes fail fast, but callers doing steady-state health checks should
    pass a more forgiving value so a momentarily busy sonar is not treated as gone.
    """
    try:
        return urllib.request.urlopen(url, timeout=timeout).read().decode()
    except Exception as error:
        logger.warning(f"Error in request: {url}: {error}")
        return None


def post(url, data, timeout=1):
    """
    Sends a POST request to "url" with "data" payload. returns response text if successful,
    None otherwise. timeout is the per-operation socket deadline in seconds, so a peer that
    accepts the connection but never replies cannot block the caller forever.
    """
    try:
        jsondataasbytes = data.encode("ascii")  # data should be bytes
        req = urllib.request.Request(url, jsondataasbytes)
        req.add_header("Content-Type", "application/json")

        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.read()

    except Exception as error:
        logger.warning(f"Error in request: {url}: {error}")
        logger.warning(data)
        return None
