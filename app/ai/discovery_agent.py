import json

from .client import complete
from .prompts import DISCOVERY
from .schemas import DiscoveryOutput


def discover(raw_page, default_category=None):
    # Collect fetched pages.
    source_pages = raw_page.pages or [
        {"url": raw_page.url, "text": raw_page.text}
    ]

    pages = [
        {
            "url": page["url"],
            "text": page["text"][:5000],
        }
        for page in source_pages
        if page.get("url") and page.get("text")
    ]

    if not pages:
        return []

    # Build batches to keep requests within a reasonable size.
    batches = []
    current_batch = []
    current_size = 0

    for page in pages:
        page_size = len(page["text"])

        if current_batch and current_size + page_size > 15000:
            batches.append(current_batch)
            current_batch = []
            current_size = 0

        current_batch.append(page)
        current_size += page_size

    if current_batch:
        batches.append(current_batch)

    # Collect actual links supplied by the scraper.
    page_links = set()

    for link in raw_page.links or []:
        if isinstance(link, dict):
            url = link.get("url")
        else:
            url = link

        if isinstance(url, str):
            page_links.add(url)

    def extract_batch(batch):
        content = json.dumps(
            {
                "url": raw_page.url,
                "pages": batch,
                "links": (raw_page.links or [])[:100],
            },
            ensure_ascii=False,
        )

        batch_text = "\n".join(page["text"] for page in batch)

        prompt = DISCOVERY

        if default_category:
            prompt += (
                f'\n\nThe configured source category is "{default_category}". '
                "Use it when appropriate."
            )

        errors = []

        for attempt in range(2):
            try:
                retry_prompt = prompt

                if errors:
                    retry_prompt += (
                        "\n\nYour previous response had these errors:\n"
                        + "\n".join(errors)
                        + "\nCorrect them. Use exact evidence quotes from "
                        "the supplied webpage text. Skip unsupported records."
                    )

                response = complete(retry_prompt, content)
                parsed = json.loads(response)

                if not isinstance(parsed, dict):
                    raise ValueError("AI response must be a JSON object")

                raw_records = parsed.get("records", [])

                if not isinstance(raw_records, list):
                    raise ValueError("records must be a list")

                cleaned_records = []

                for item in raw_records:
                    if not isinstance(item, dict):
                        continue

                    record = dict(item)

                    # Preserve subject information in description.
                    subject = record.pop("subject", None)

                    if isinstance(subject, str):
                        subject = subject.strip()
                    else:
                        subject = None

                    # Keep only exact evidence found in the supplied pages.
                    valid_evidence = []

                    for evidence in record.get("evidence") or []:
                        if not isinstance(evidence, dict):
                            continue

                        quote = evidence.get("quote")
                        field = evidence.get("field")

                        if (
                            isinstance(quote, str)
                            and quote.strip()
                            and quote in batch_text
                            and isinstance(field, str)
                        ):
                            valid_evidence.append(
                                {
                                    "field": field,
                                    "quote": quote,
                                }
                            )

                    # A record without verifiable title evidence is skipped.
                    title_evidence = next(
                        (
                            evidence
                            for evidence in valid_evidence
                            if evidence["field"].lower() == "title"
                        ),
                        None,
                    )

                    if not title_evidence:
                        continue

                    title = record.get("title")

                    if not isinstance(title, str) or not title.strip():
                        continue

                    # Determine the actual fetched page containing title evidence.
                    matching_page = next(
                        (
                            page
                            for page in batch
                            if title_evidence["quote"] in page["text"]
                        ),
                        None,
                    )

                    if not matching_page:
                        continue

                    # Always use the fetched page URL, never a document URL.
                    record["source_url"] = matching_page["url"]

                    # Only retain application/resource links found by the scraper.
                    apply_url = record.get("apply_url")

                    if apply_url not in page_links:
                        record["apply_url"] = None

                    # Unsupported claims must not survive extraction.
                    for field in (
                        "deadline",
                        "eligibility",
                        "stipend_or_reward",
                        "published_date",
                    ):
                        if record.get(field) is not None:
                            supported = any(
                                evidence["field"].lower() == field
                                for evidence in valid_evidence
                            )

                            if not supported:
                                record[field] = None

                    # Preserve subject only when it appears in source text.
                    if subject and subject in batch_text:
                        description = record.get("description") or ""
                        record["description"] = (
                            f"Subject: {subject}. {description}"
                        ).strip()

                        valid_evidence.append(
                            {
                                "field": "description",
                                "quote": subject,
                            }
                        )

                    # Keep descriptions only when supported by evidence.
                    if record.get("description") and not any(
                        evidence["field"].lower() == "description"
                        for evidence in valid_evidence
                    ):
                        record["description"] = None

                    record["evidence"] = valid_evidence
                    cleaned_records.append(record)

                output = DiscoveryOutput.model_validate(
                    {"records": cleaned_records}
                )

                return output.records

            except Exception as exc:
                errors.append(str(exc))

        raise RuntimeError(
            "Discovery extraction failed validation: "
            + "; ".join(errors)
        )

    def extract_with_fallback(batch):
        try:
            return extract_batch(batch)

        except RuntimeError:
            if len(batch) == 1:
                raise

            midpoint = len(batch) // 2

            return (
                extract_with_fallback(batch[:midpoint])
                + extract_with_fallback(batch[midpoint:])
            )

    records = []

    for batch in batches:
        records.extend(extract_with_fallback(batch))

    return records