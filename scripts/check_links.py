#!/usr/bin/env python3
"""
Check the learning in the published catalogue and report problems.

Reads the catalogue's data from index.html, then checks:
- every learning link, including each listing of a course listed more than once
- Microsoft exams and AWS certifications named in course titles, for retirement notices
- learning whose "available until" date has passed

Writes a Markdown report that sorts problems into new ones, ones already on
the catalogue's Issues page, and ones on the Issues page that now look fixed.
It only reports. Changes to the catalogue are made by a person.

Usage: python3 scripts/check_links.py [--out report.md] [--limit N]
"""

import argparse
import concurrent.futures
import datetime
import html
import json
import os
import re
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "..", "index.html")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
EXAM_PAGE = "https://learn.microsoft.com/en-gb/credentials/certifications/exams/{}/"
MS_EXAM = re.compile(r"\b((?:AZ|DP|AI|SC|PL|MS|GH|AB|MB)-\d{3,4})\b")
AWS_HOME = "https://aws.amazon.com/certification/"
AWS_CERT_PAGE = AWS_HOME + "certified-{}/"
# "AWS Certified DevOps Engineer – Professional", "...Solutions Architect Professional Certification in a Box"
# Course titles that use a different name from the AWS certification page
AWS_PAGE_NAMES = {"security-engineer-specialty": "security-specialty"}
AWS_CERT = re.compile(r"AWS Certified ((?:[A-Z][A-Za-z]*\s+)*?)[–-]?\s*(Practitioner|Associate|Professional|Specialty)\b")

# Sites that block automated checks, so a failure there doesn't mean the link is broken
BLOCKS_BOTS = ["security.gov.uk", "events.hashicorp.com", "splashthat.com", "mylearn.oracle.com", "ai.gov.uk"]


def load():
    page = open(PAGE, encoding="utf-8").read()
    return json.loads(re.search(r"const D=(\{.*?\});\n", page, re.S).group(1))


def fetch(url):
    """Status code, final URL and page title, using curl so it follows redirects like a browser."""
    with tempfile.NamedTemporaryFile() as f:
        r = subprocess.run(["curl", "-sL", "-m", "30", "-A", UA, "-H", "Accept-Language: en-GB",
                            "-o", f.name, "-w", "%{http_code} %{url_effective}", url],
                           capture_output=True, text=True)
        body = open(f.name, encoding="utf-8", errors="ignore").read(3_000_000)
    code, _, final = (r.stdout or "000 ").partition(" ")
    title = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ",
                  re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body, flags=re.S))))
    return int(code or 0), final, html.unescape(title.group(1)).strip() if title else "", text


def check_link(url):
    """None if the link works, otherwise (kind, what happened). kind is "broken" or "unchecked"."""
    code, final, title, text = fetch(url)
    host = url.split("/")[2]
    if re.search(r"(login|signin|sign-in|sso|auth)[^/]*\.|/(login|signin|sso)\b", final.split("?")[0], re.I) and final != url:
        return "unchecked", "The link goes to a sign-in page"
    if code in (401, 403, 429) or (code == 0 and any(h in host for h in BLOCKS_BOTS)):
        return "unchecked", f"The site blocked the check ({code or 'no response'})"
    if code == 0:
        return "broken", "No response"
    if code >= 400:
        return "broken", f"The page returns {code}" + (" (page not found)" if code in (404, 410) else "")
    if "learn.microsoft.com" in host and "/training/browse" in final and "/browse" not in url:
        return "broken", "Microsoft has withdrawn the course: the link opens its training search"
    if "governmentcampus" in host and "Error page" in title:
        return "broken", "The prospectus page is missing"
    if "governmentcampus" in host and "/04-professions/" in final:
        return "broken", "There's no prospectus page for the course: the link goes to a profession page"
    if re.search(r"\b(page not found|not found|404)\b", title, re.I):
        return "broken", f"The page says \"{title[:80]}\""
    return None


def aws_slug(match):
    """The certification's page name, for example "devops-engineer-professional"."""
    words = match.group(1).split() + [match.group(2)]
    if words[-1] == "Practitioner" and words[0] == "Cloud":
        words = ["cloud", "practitioner"]
    slug = "-".join(w.lower() for w in words)
    return AWS_PAGE_NAMES.get(slug, slug)


def check_aws(slug, overview):
    """None if the certification is current, otherwise what AWS says about it."""
    status, final, _, text = fetch(AWS_CERT_PAGE.format(slug))
    if status >= 400:
        return None  # a name we can't map to a page; that isn't a retirement
    if final.rstrip("/") == AWS_HOME.rstrip("/"):
        return "AWS no longer has a page for this certification, which usually means it's retired"
    m = re.search(r"(will be retired on [A-Z][a-z]+ \d{1,2}, \d{4}|was retired on [A-Z][a-z]+ \d{1,2}, \d{4}|"
                  r"has been retired|is retired)", text, re.I)
    if m:
        return m.group(1)[0].upper() + m.group(1)[1:]
    # The full name, level included, so a note about Solutions Architect - Professional
    # doesn't also match Solutions Architect - Associate
    name = r"[\s\-–]+".join(re.escape(w) for w in slug.split("-"))
    m = re.search(name + r"\s*\(retires ([A-Z][a-z]+ \d{1,2}, \d{4})\)", overview, re.I)
    return f"Retires on {m.group(1)}" if m else None


def check_exam(code):
    """None if the exam is current, otherwise its retirement notice."""
    status, _, _, text = fetch(EXAM_PAGE.format(code.lower()))
    if status >= 400:
        return None  # GitHub exams and course codes such as AI-3016 have no exam page; that isn't a retirement
    m = re.search(r"(will retire on [A-Z][a-z]+ \d{1,2}, \d{4}|retired on [A-Z][a-z]+ \d{1,2}, \d{4}|"
                  r"this (?:exam|certification)[^.]{0,60}(?:is|are|was) retired)", text, re.I)
    return m.group(1)[0].upper() + m.group(1)[1:] if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="link-check-report.md")
    ap.add_argument("--limit", type=int, default=0, help="check only the first N links, for testing")
    args = ap.parse_args()
    data = load()
    today = datetime.date.today()

    # Every link, with the course and topics it appears under
    links = {}
    for c in data["C"]:
        for x in c["L"]:
            for w in [x] + x.get("where", []):
                url = w.get("l", "")
                if url.startswith("http"):
                    e = links.setdefault(url, {"n": x["n"], "pl": w.get("pl", ""), "t": set()})
                    e["t"].add(c["n"])
    known = {r["l"] for s in data.get("I", []) for r in s["rows"] if r.get("l")}
    known_links = {r["l"] for s in data.get("I", []) if s["h"].startswith("Links") for r in s["rows"] if r.get("l")}

    urls = sorted(links)[: args.limit or None]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results = dict(zip(urls, pool.map(check_link, urls)))

    # Exams and certifications named in course titles: (vendor, code) -> page, status, courses
    certs = {}
    for c in data["C"]:
        for x in c["L"]:
            for m in MS_EXAM.findall(x["n"]):
                certs.setdefault(("Microsoft", m.upper()), {"page": EXAM_PAGE.format(m.lower()), "courses": set()})["courses"].add(x["n"])
            for m in AWS_CERT.finditer(x["n"]):
                slug = aws_slug(m)
                certs.setdefault(("AWS", slug), {"page": AWS_CERT_PAGE.format(slug), "courses": set()})["courses"].add(x["n"])
    overview = fetch(AWS_HOME)[3]
    keys = sorted(certs)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        statuses = pool.map(lambda k: check_exam(k[1]) if k[0] == "Microsoft" else check_aws(k[1], overview), keys)
        for k, st in zip(keys, statuses):
            certs[k]["status"] = st

    closed = {}
    for c in data["C"]:
        for x in c["L"]:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", x.get("u", "")) and datetime.date.fromisoformat(x["u"]) < today:
                closed.setdefault((x["n"], x["u"]), set()).add(c["n"])

    broken = {u: r for u, r in results.items() if r and r[0] == "broken"}
    unchecked = {u: r for u, r in results.items() if r and r[0] == "unchecked"}
    new = {u: r for u, r in broken.items() if u not in known}
    still = {u: r for u, r in broken.items() if u in known}
    fixed = sorted(u for u in known_links if u in results and results[u] is None)
    retired = {k: v for k, v in certs.items() if v["status"]}

    def row(u, what):
        e = links[u]
        return f"| [{e['n']}]({u}) | {e['pl'] or '-'} | {', '.join(sorted(e['t']))} | {what} |"

    counts = {v: sum(1 for k in certs if k[0] == v) for v in ("Microsoft", "AWS")}
    out = [f"Checked {len(urls)} links, {counts['Microsoft']} Microsoft exams and {counts['AWS']} AWS certifications "
           f"on {today:%-d %B %Y}.", ""]
    out += [f"- **New broken links:** {len(new)}", f"- **Already on the Issues page and still broken:** {len(still)}",
            f"- **On the Issues page but now working:** {len(fixed)}",
            f"- **Exams and certifications retired or retiring:** {len(retired)}",
            f"- **Learning past its \"available until\" date:** {len(closed)}",
            f"- **Couldn't check (the site blocks automated checks or needs a sign-in):** {len(unchecked)}", ""]
    if new:
        out += ["## New broken links", "", "| Learning | Platform | Topics | What happened |", "|---|---|---|---|"]
        out += [row(u, r[1]) for u, r in sorted(new.items(), key=lambda t: links[t[0]]["n"].lower())] + [""]
    if fixed:
        out += ["## On the Issues page but now working", "",
                "These links worked in this check. Check them by hand, then update the catalogue.", ""]
        out += [f"- [{links[u]['n']}]({u})" for u in fixed] + [""]
    if retired:
        out += ["## Exams and certifications retired or retiring", "",
                "| Vendor | Exam or certification | What the vendor says | Courses in the catalogue |", "|---|---|---|---|"]
        out += [f"| {k[0]} | [{k[1] if k[0] == 'Microsoft' else k[1].replace('-', ' ').title()}]({v['page']}) | {v['status']} | "
                f"{'; '.join(sorted(v['courses']))} |" for k, v in sorted(retired.items())] + [""]
    if closed:
        out += ["## Past its \"available until\" date", "", "| Learning | Available until | Topics |", "|---|---|---|"]
        out += [f"| {n} | {u} | {', '.join(sorted(t))} |" for (n, u), t in sorted(closed.items())] + [""]
    if still:
        out += ["<details><summary>Already on the Issues page and still broken</summary>", "",
                "| Learning | Platform | Topics | What happened |", "|---|---|---|---|"]
        out += [row(u, r[1]) for u, r in sorted(still.items(), key=lambda t: links[t[0]]["n"].lower())] + ["", "</details>", ""]
    if unchecked:
        hosts = {}
        for u in unchecked:
            hosts[u.split("/")[2]] = hosts.get(u.split("/")[2], 0) + 1
        out += ["<details><summary>Couldn't check</summary>", "",
                "These sites block automated checks or need a sign-in, so check them by hand from time to time.", ""]
        out += [f"- {h}: {n} links" for h, n in sorted(hosts.items())] + ["", "</details>", ""]
    open(args.out, "w", encoding="utf-8").write("\n".join(out))
    print("\n".join(out[:9]))


if __name__ == "__main__":
    main()
