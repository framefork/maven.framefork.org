"""Downloads public files. No login and no token is ever sent."""
import http.client
import time
import urllib.error
import urllib.request

from refused import Refused, quoted

RETRY_SECONDS = 5


def get(url, size):
    """At most one byte more than size, which is enough to see a difference. None if the server does not have the file."""
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                content = response.read(size + 1)
                if len(content) > size or not response.length:  # length: what is still missing according to the server
                    return content
                problem = "the answer was cut off"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            problem = f"HTTP {e.code}"
            if e.code != 429 and e.code < 500:
                break
        except (OSError, http.client.HTTPException) as e:
            problem = quoted(e)
        time.sleep(attempt * RETRY_SECONDS)
    raise Refused(f"cannot read {url}: {problem}. Try again later")
