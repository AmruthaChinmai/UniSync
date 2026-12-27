from dataclasses import dataclass
from urllib.parse import urlparse, urljoin
import ipaddress, logging, socket, time, requests
from bs4 import BeautifulSoup
from urllib.robotparser import RobotFileParser

UA = "UniSyncAcademicInfoBot/1.0 (respectful, contact site administrator)"
log = logging.getLogger(__name__)
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5


class URLValidationError(ValueError):
    """Raised when a source URL cannot safely be fetched."""


def resolve_public_addresses(hostname, attempts=2):
    """Resolve a host through Python's resolver and accept only global IPs."""
    last_error = None
    for attempt in range(attempts):
        try:
            results = socket.getaddrinfo(
                hostname, 443, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
            )
            addresses = tuple(sorted({item[4][0] for item in results}))
            if not addresses:
                raise URLValidationError(f"Hostname {hostname!r} returned no addresses.")
            non_public = [address for address in addresses if not ipaddress.ip_address(address).is_global]
            log.info("Resolved %s to %s", hostname, ", ".join(addresses))
            if non_public:
                raise URLValidationError(
                    f"Hostname {hostname!r} resolved to non-public address(es): {', '.join(non_public)}."
                )
            return addresses
        except (socket.gaierror, OSError) as exc:
            last_error = exc
            log.warning("DNS resolution attempt %s/%s for %s failed: %s", attempt + 1, attempts, hostname, exc)
            if attempt + 1 < attempts:
                time.sleep(0.2)
    raise URLValidationError(f"Could not resolve hostname {hostname!r}: {last_error}.")


def validate_public_url_or_raise(url):
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise URLValidationError("URL is malformed.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise URLValidationError("URL must be an HTTP or HTTPS URL without embedded credentials.")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise URLValidationError("Local network hostnames are not permitted.")
    resolve_public_addresses(host)
    return parsed

def validate_public_url(url):
    try:
        validate_public_url_or_raise(url)
        return True
    except URLValidationError:
        return False

@dataclass
class RawPage:
    url: str
    text: str
    links: list
    pages: list = None
    entries: list = None

def fetch_url(url, selector=None):
    original = validate_public_url_or_raise(url)
    session = requests.Session(); session.headers.update({"User-Agent": UA})
    current_url = url
    checked_robots = set()
    for _ in range(MAX_REDIRECTS + 1):
        current = validate_public_url_or_raise(current_url)
        origin = f"{current.scheme}://{current.netloc}"
        if origin not in checked_robots:
            try:
                robots_resp = session.get(f"{origin}/robots.txt", timeout=8, allow_redirects=False)
                if robots_resp.status_code < 400:
                    rp = RobotFileParser(); rp.parse(robots_resp.text.splitlines())
                    if not rp.can_fetch(UA, current_url): raise PermissionError("robots.txt disallows this URL.")
            except requests.RequestException:
                pass
            checked_robots.add(origin)
        response = session.get(current_url, timeout=15, allow_redirects=False)
        if response.status_code not in REDIRECT_STATUSES:
            break
        location = response.headers.get("Location")
        if not location:
            raise URLValidationError("Source returned a redirect without a destination.")
        current_url = urljoin(current_url, location)
    else:
        raise URLValidationError(f"Source exceeded the {MAX_REDIRECTS}-redirect limit.")
    response.raise_for_status()
    # Every hop, including the final URL, must have passed public DNS/IP checks.
    validate_public_url_or_raise(response.url)
    if "html" not in response.headers.get("Content-Type", "").lower(): raise ValueError("Source did not return an HTML page.")
    soup = BeautifulSoup(response.text, "html.parser")
    for x in soup(["script", "style", "noscript", "svg"]): x.decompose()
    scope = soup.select_one(selector) if selector else soup.body or soup
    if scope is None: scope = soup

    # RGUKT's public E-Notice page is a collection of independent accordion
    # cards. Keeping it as one large page lets navigation text crowd out the
    # notices and encourages the LLM to merge many notices into one result.
    # Treat every card as its own source page instead. This is deliberately
    # based on public page structure, not on a hostname exception.
    notice_pages = []; notice_entries = []
    for item in scope.select(".notice-item"):
        item_text = " ".join(item.stripped_strings)[:5000]
        if item_text:
            notice_pages.append({"url": response.url, "text": item_text})
            subject = item.select_one(".notice-subject")
            title = subject.get_text(" ", strip=True) if subject else item_text.split(" Dear ", 1)[0]
            notice_entries.append({"title": title[:500], "description": item_text})
        if notice_pages:
         text = "\n".join(page["text"] for page in notice_pages)[:40000]
        return RawPage(response.url, text, [], notice_pages, notice_entries)

    text = " ".join(scope.stripped_strings)[:40000]

    links = []
    seen_links = set()

    for a in scope.find_all("a", href=True):
        href = urljoin(response.url, a["href"])
        parsed_link = urlparse(href)

        if (
            parsed_link.scheme in ("http", "https")
            and parsed_link.hostname
            and href not in seen_links
            and len(links) < 100
        ):
            seen_links.add(href)
            links.append({
                "text": a.get_text(" ", strip=True)[:250],
                "url": href
            })

    return RawPage(
        response.url,
        text,
        links,
        [{"url": response.url, "text": text}]
    )