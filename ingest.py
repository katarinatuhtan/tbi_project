# ingest.py
import os
import re
import time
import json
import hashlib
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document
from langchain_community.embeddings import OllamaEmbeddings

BASE_URL = "https://www.punat.hr/"
OUT_DIR = "vectorstore/chroma"
RAW_DUMP = "data/raw_pages.json"

MAX_PAGES = 140          # za prototip dovoljno (podesi po potrebi)
REQUEST_SLEEP = 0.4      # pristojno prema serveru

HEADERS = {
    "User-Agent": "PunatAIPrototype/1.0 (demo)"
}

def clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text

def extract_main_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    main = soup.find("main")
    if not main:
        main = soup.body or soup

    text = main.get_text(separator=" ")
    return clean_text(text)

def page_title(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    t = soup.find("title")
    return clean_text(t.get_text()) if t else ""

def is_same_domain(url: str) -> bool:
    try:
        return urlparse(url).netloc == urlparse(BASE_URL).netloc
    except Exception:
        return False

def normalize_url(url: str) -> str:
    u = url.split("#")[0]
    return u.rstrip("/")

def should_skip(url: str) -> bool:
    lowered = url.lower()
    skip_ext = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".mp4", ".mp3", ".zip", ".rar", ".7z", ".xml")
    if lowered.endswith(skip_ext):
        return True
    # preskoči "mailto:" i slično
    if lowered.startswith("mailto:") or lowered.startswith("tel:"):
        return True
    return False

def crawl(start_url: str):
    visited = set()
    queue = [start_url]
    pages = []

    while queue and len(visited) < MAX_PAGES:
        url = normalize_url(queue.pop(0))
        if url in visited:
            continue
        if not is_same_domain(url) or should_skip(url):
            visited.add(url)
            continue

        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            ctype = r.headers.get("Content-Type", "")
            if r.status_code != 200 or "text/html" not in ctype:
                visited.add(url)
                continue

            html = r.text
            visited.add(url)

            text = extract_main_text(html)
            title = page_title(html)

            # spremi samo ako ima smislenog sadržaja
            if len(text) > 350:
                pages.append({"url": url, "title": title, "text": text})

            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                next_url = urljoin(url, href)
                next_url = normalize_url(next_url)

                if next_url not in visited and is_same_domain(next_url) and not should_skip(next_url):
                    queue.append(next_url)

            time.sleep(REQUEST_SLEEP)

        except Exception:
            visited.add(url)
            continue

    return pages

def stable_id(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]

def build_documents(pages):
    docs = []
    for p in pages:
        metadata = {"source": p["url"], "title": p.get("title", "")}
        docs.append(Document(page_content=p["text"], metadata=metadata))
    return docs

def main():
    print(f"Crawlam: {BASE_URL} (max {MAX_PAGES} stranica)")
    pages = crawl(BASE_URL)

    os.makedirs(os.path.dirname(RAW_DUMP), exist_ok=True)
    with open(RAW_DUMP, "w", encoding="utf-8") as f:
        json.dump(pages, f, ensure_ascii=False, indent=2)

    print(f"Pronađeno smislenih stranica: {len(pages)} (raw dump: {RAW_DUMP})")

    docs = build_documents(pages)

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=1200,
        chunk_overlap=200,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    split_docs = splitter.split_documents(docs)
    print(f"Chunkova ukupno: {len(split_docs)}")

    # Lokalni embeddings preko Ollama
    # Preporuka: bge-m3 (odličan multilingual retrieval)
    embeddings = OllamaEmbeddings(model="bge-m3")

    os.makedirs(OUT_DIR, exist_ok=True)

    ids = []
    for d in split_docs:
        ids.append(stable_id(d.metadata.get("source", "") + "|" + d.page_content[:200]))

    vectordb = Chroma.from_documents(
        documents=split_docs,
        embedding=embeddings,
        persist_directory=OUT_DIR,
        ids=ids,
    )
    vectordb.persist()

    print(f"✅ Vektorska baza spremna u: {OUT_DIR}")
    print("✅ Gotovo. Sad pokreni: streamlit run app.py")

if __name__ == "__main__":
    main()
