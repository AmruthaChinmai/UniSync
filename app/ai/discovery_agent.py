import json
from .client import complete
from .prompts import DISCOVERY
from .schemas import DiscoveryOutput

def discover(raw_page):
    # Keep each request below free-tier provider limits, but process every
    # fetched page. The previous version stopped after the first 12,000
    # characters, which silently excluded most cards from notice collections.
    source_pages = raw_page.pages or [{"url":raw_page.url,"text":raw_page.text}]
    # Free-tier providers can rate limit oversized page aggregates. Never send
    # more than 15,000 cleaned characters in a single extraction request.
    pages = [{"url": page["url"], "text": page["text"][:5000]} for page in source_pages if page["text"]]
    batches=[]; batch=[]; size=0
    for page in pages:
        if batch and size + len(page["text"]) > 15000:
            batches.append(batch); batch=[]; size=0
        batch.append(page); size += len(page["text"])
    if batch: batches.append(batch)

    def extract_batch(batch):
        content = json.dumps({"url": raw_page.url, "pages": batch, "links": raw_page.links[:20]}, ensure_ascii=False)
        errors = []
        for _ in range(2):
            try:
                parsed = json.loads(complete(DISCOVERY, content))
                output = DiscoveryOutput.model_validate(parsed)
                page_urls = {p["url"] for p in batch}
                batch_text = "\n".join(p["text"] for p in batch)
                page_links = {link.get("url") for link in raw_page.links}
                for record in output.records:
                    if record.source_url not in page_urls:
                        raise ValueError("Record source URL was not one of the fetched source pages")
                    for ev in record.evidence:
                        if ev.quote not in batch_text:
                            raise ValueError(f"Evidence for {ev.field} was not present in source text")
                    for field in ("eligibility", "stipend_or_reward", "deadline", "apply_url"):
                        value = getattr(record, field)
                        if value is not None and not any(ev.field == field for ev in record.evidence):
                            raise ValueError(f"{field} must have an exact evidence quote")
                    if record.apply_url and record.apply_url not in page_links:
                        raise ValueError("Application URL was not one of the scraped page links")
                return output.records
            except Exception as exc:
                errors.append(str(exc))
        raise RuntimeError("Discovery extraction failed validation: " + "; ".join(errors))

    def extract_with_fallback(batch):
        try:
            return extract_batch(batch)
        except RuntimeError:
            # Some providers reject a large extraction request even when it is
            # below the normal context limit. Split only that failed batch so
            # one detailed notice cannot prevent all remaining notices.
            if len(batch) == 1:
                raise
            midpoint = len(batch) // 2
            return extract_with_fallback(batch[:midpoint]) + extract_with_fallback(batch[midpoint:])

    records=[]
    for batch in batches:
        records.extend(extract_with_fallback(batch))
    return records
