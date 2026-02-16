# app.py
import re
import io
import csv
import time
import uuid

import streamlit as st

from langchain_community.vectorstores import Chroma
from langchain_community.embeddings import OllamaEmbeddings
from langchain_community.chat_models import ChatOllama
from langchain_core.messages import HumanMessage, SystemMessage

from prompt import DISCLAIMER, ROLE_HINTS, SYSTEM_TEMPLATE

CHROMA_DIR = "vectorstore/chroma"

# GDPR / osobni podaci (heuristika, dovoljno za prototip)
SENSITIVE_PATTERNS = [
    r"\bOIB\b",
    r"\b\d{11}\b",  # mogući OIB (11 znamenki)
    r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",  # email
    r"\b(?:\+?\d{1,3})?[\s\-]?\d{2,3}[\s\-]?\d{3}[\s\-]?\d{3,4}\b",  # telefon (šire)
    r"\b(adresa|ulica|kućni broj|broj kuće|poštanski broj)\b",
    r"\b(ime i prezime|prezime|datum rođenja|rođen|rođena)\b",
]

def contains_sensitive(text: str) -> bool:
    if not text:
        return False
    t = text.strip()
    for p in SENSITIVE_PATTERNS:
        if re.search(p, t, flags=re.IGNORECASE):
            return True
    return False

def build_system_prompt(role: str) -> str:
    role_hint = ROLE_HINTS.get(role, ROLE_HINTS["Građanin"])
    return SYSTEM_TEMPLATE.format(role_hint=role_hint)

def retrieve_context(vectordb, query: str, k: int = 4) -> str:
    docs = vectordb.similarity_search(query, k=k)
    if not docs:
        return ""
    parts = []
    for i, d in enumerate(docs, start=1):
        title = (d.metadata.get("title") or "").strip()
        src = d.metadata.get("source", "")
        snippet = (d.page_content or "").strip()
        parts.append(f"[Dokument {i}] {title}\nIzvor: {src}\nSadržaj: {snippet}")
    return "\n\n".join(parts)

def generate_answer(llm, role: str, vectordb, user_query: str) -> str:
    # Ako korisnik unese osobne podatke -> odbij (i wipe će se okinuti gore)
    if contains_sensitive(user_query):
        return (
            "Ne mogu pomoći s unosom ili obradom osobnih podataka. "
            "Molim ne unosite OIB, adresu, e-mail ili telefonski broj. "
            "Za službene upite koristite službene kontakte Općine Punat na punat.hr."
        )

    context = retrieve_context(vectordb, user_query, k=4)
    sys_prompt = build_system_prompt(role)

    if context:
        user_content = (
            f"Kontekst (iz punat.hr):\n{context}\n\n"
            f"Pitanje korisnika: {user_query}\n\n"
            "Odgovori isključivo na temelju konteksta. "
            "Ako odgovor nije u kontekstu, reci da informacija nije dostupna na punat.hr "
            "i predloži provjeru punat.hr ili kontakt Općine."
        )
    else:
        user_content = (
            f"Nema pronađenog konteksta iz punat.hr za ovo pitanje.\n"
            f"Pitanje korisnika: {user_query}\n\n"
            "Reci da nema dovoljno informacija u dostupnim podacima i uputi korisnika na punat.hr ili kontakt."
        )

    msgs = [SystemMessage(content=sys_prompt), HumanMessage(content=user_content)]
    res = llm.invoke(msgs)
    return res.content

def trigger_auto_wipe(reason: str):
    st.session_state["wipe_triggered"] = True
    st.session_state["wipe_reason"] = reason
    st.session_state["wipe_at"] = time.time() + 5  # za 5 sekundi

def maybe_run_wipe():
    """Ako je wipe aktiviran, pokaži countdown i obriši razgovor nakon 5 sekundi."""
    if not st.session_state.get("wipe_triggered"):
        return

    remaining = int(max(0, st.session_state["wipe_at"] - time.time()))
    st.error(f"🔒 {st.session_state.get('wipe_reason','')} Brisanje razgovora za {remaining}s…")

    if remaining > 0:
        time.sleep(1)
        st.rerun()

    # obriši razgovor i pomoćna stanja
    st.session_state["messages"] = []
    st.session_state["wipe_triggered"] = False
    st.session_state["wipe_reason"] = ""
    st.session_state["wipe_at"] = 0

    st.success("✅ Razgovor je obrisan iz aplikacije (sesija).")
    time.sleep(1)
    st.rerun()

def chat_to_csv_bytes(messages):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["role", "content"])
    for m in messages:
        writer.writerow([m.get("role", ""), m.get("content", "")])
    return output.getvalue().encode("utf-8")

def main():
    st.set_page_config(page_title="Općina Punat – AI asistent (lokalni prototip)", layout="centered")
    st.title("Općina Punat – AI asistent (lokalni prototip)")

    st.info(DISCLAIMER)

    # inicijalizacija session state
    if "messages" not in st.session_state:
        st.session_state["messages"] = []
    if "wipe_triggered" not in st.session_state:
        st.session_state["wipe_triggered"] = False
        st.session_state["wipe_reason"] = ""
        st.session_state["wipe_at"] = 0

    # ako je wipe okinut, odradi countdown + brisanje
    maybe_run_wipe()

    role = st.radio("Odaberite ulogu:", ["Građanin", "Turist"], horizontal=True)

    # Lokalni LLM preko Ollama
    llm = ChatOllama(
        model="llama3.1:8b",
        temperature=0.2,
    )

    # Lokalni embeddings preko Ollama + Chroma
    embeddings = OllamaEmbeddings(model="bge-m3")
    vectordb = Chroma(persist_directory=CHROMA_DIR, embedding_function=embeddings)

    # Prikaz povijesti razgovora
    for m in st.session_state["messages"]:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])

    # Unos korisnika
    user_query = st.chat_input("Upišite pitanje (bez osobnih podataka)…")
    if user_query:
        # spremi korisničku poruku
        st.session_state["messages"].append({"role": "user", "content": user_query})

        # ako su osobni podaci -> okini wipe i stop
        if contains_sensitive(user_query):
            trigger_auto_wipe("Detektirani osobni podaci u korisničkom unosu.")
            st.rerun()

        with st.chat_message("user"):
            st.markdown(user_query)

        with st.chat_message("assistant"):
            with st.spinner("Tražim informacije u punat.hr bazi…"):
                resp = generate_answer(llm, role, vectordb, user_query)
                st.markdown(resp)

        # spremi odgovor
        st.session_state["messages"].append({"role": "assistant", "content": resp})

        # ako se u odgovoru pojave osobni podaci -> wipe
        if contains_sensitive(resp):
            trigger_auto_wipe("Detektirani osobni podaci u odgovoru asistenta.")
            st.rerun()

    st.divider()

    col1, col2, col3 = st.columns(3)

    with col1:
        if st.button("Reset razgovora"):
            st.session_state["messages"] = []
            st.rerun()

    with col2:
        if st.session_state.get("messages"):
            csv_bytes = chat_to_csv_bytes(st.session_state["messages"])
            filename = f"punat-chat-{uuid.uuid4().hex[:8]}.csv"
            st.download_button(
                label="Preuzmi razgovor (CSV)",
                data=csv_bytes,
                file_name=filename,
                mime="text/csv",
            )
        else:
            st.caption("Nema razgovora za export.")

    with col3:
        st.caption("Razgovori se ne pohranjuju trajno (samo sesija).")

if __name__ == "__main__":
    main()
