# Autonomous Multilingual Scientific Dictionary Pipeline

**An autonomous NLP system for extracting, classifying, translating, and curating domain-specific technical terminology from government annual reports into structured bilingual (English-Hindi) dictionaries.**

Built for the Ministry of Earth Sciences (MoES), Government of India, and its constituent research organizations.

---

## Table of Contents

- [Overview](#overview)
- [System Architecture](#system-architecture)
- [Project Structure](#project-structure)
- [Installation](#installation)
- [Usage](#usage)
- [Technologies](#technologies)
- [Documentation](#documentation)
- [Author](#author)
- [License](#license)

---

## Overview

The Ministry of Earth Sciences oversees 11+ specialized research organizations (INCOIS, NIO, IMD, IITM, NIOT, NCPOR, and others) that publish annual reports containing thousands of domain-specific scientific terms. This pipeline automates the end-to-end process of:

1. **Ingesting** PDF annual reports (native text and scanned images via OCR)
2. **Extracting** candidate technical terms using spaCy NLP (POS tagging, NER, noun chunks)
3. **Filtering** noise through a 400+ word deterministic firewall and regex-based rules
4. **Classifying** terms into 7 scientific domains (Ocean Science, Meteorology, Geoscience, etc.)
5. **Translating** terms and definitions into Hindi (Devanagari) using Google Translate
6. **Generating** publication-ready Excel dictionaries with formatted styling

The system processes 100+ annual reports across 11 organizations with crash-resilient state management, multi-provider LLM failover, and real-time monitoring.

---

## System Architecture

![System Architecture](docs/sys.png)

The diagram summarizes the five-stage pipeline: ingestion, NLP processing, quality firewall, LLM translation, and output generation. Persistent JSON caches keep the workflow resumable and reduce repeated work.

---

## Project Structure

- `agent/` - autonomous pipeline, scraper, router, and orchestration code
- `core/` - PDF extraction, Excel export, quality checks, token management
- `ui/` - Streamlit app, Flask dashboard, and UI-specific LLM helpers
- `docs/` - report and architecture diagram assets
- `report_pdfs/` - input annual reports
- `dictionaries/` - generated Excel dictionaries

---

## Installation

1. Create and activate a virtual environment.
2. Install dependencies with `pip install -r requirements.txt`.
3. Download the spaCy model with `python -m spacy download en_core_web_sm`.
4. Add your API keys to `.env`.

---

## Usage

- Run the autonomous pipeline with `python -m agent.agent`.
- Start the dashboard with `python -m ui.dashboard`.
- Launch the interactive app with `python -m ui.app`.

---

## Technologies

| Component | Technology |
|-----------|------------|
| Language | Python 3.11+ |
| NLP | spaCy, en_core_web_sm |
| PDF Processing | PyMuPDF, pymupdf4llm |
| OCR | Gemini Vision |
| LLMs | Ollama, Gemini, Groq, OpenRouter, Cerebras, Together, SambaNova |
| Translation | Google Translate API |
| Storage | JSON caches, openpyxl, pandas |
| UI | Streamlit, Flask |

---

## Documentation

The full technical report is available at [docs/report.md](docs/report.md). It covers the architecture, algorithms, implementation, and performance results.

---

## Author

**Sai Vidith**

---

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
