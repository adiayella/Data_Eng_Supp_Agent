# 🛠️ Data Engineering Support Agent

An AI-powered support agent for Snowflake, Apache Spark, and ETL pipeline issues. Ask a question, get a detailed, actionable answer instantly — backed by a curated knowledge base and Gemini 2.5 Flash.

---

## 📸 Screenshot

![Data Engineering Support Agent](assets/output.png)

---

## 🎬 Demo

![Demo](assets/demo.gif)

---

## 🚀 Getting Started

### 1. Clone / navigate to the project

```bash
cd /Users/adiayella/cx_agent
```

### 2. Install dependencies

```bash
pip3 install -r requirements.txt
```

### 3. Add your Gemini API key

Get a free key at [aistudio.google.com](https://aistudio.google.com) → **Get API key**.

```bash
# .env
GOOGLE_API_KEY=your_key_here
```

### 4. Run the web app

```bash
python3 app.py
```

Then open **http://localhost:8080** in your browser.

---

## 💬 What You Can Ask

| Category | Example Questions |
|---|---|
| ❄️ **Snowflake** | Credits unexpectedly high, COPY INTO skipping rows, query timeouts, OOM errors |
| ⚡ **Apache Spark** | OutOfMemoryError on executor, data skew, too many small files, FileNotFoundException |
| 🔄 **ETL Pipelines** | Duplicate records, schema mismatches, missing data, slow pipelines |

---

## 🗂️ Project Structure

```
cx_agent/
├── app.py              # Flask web server + LangChain agent
├── agent.py            # CLI version of the agent
├── knowledge_base.py   # 12 curated data engineering problems + keyword search
├── requirements.txt
├── .env                # Your Gemini API key (not committed)
├── templates/
│   └── index.html      # Web UI
└── assets/
    ├── output.png       # Screenshot
    ├── output_demo.mov  # Original screen recording
    └── demo.gif         # Converted GIF (embedded in README)
```

---

## 🧠 How It Works

1. User submits a question via the web UI
2. LangChain agent calls the `search_data_engineering_kb` tool — a keyword search over 12 hand-curated problem/solution pairs
3. Retrieved context is passed to **Gemini 2.5 Flash** along with a system prompt
4. Gemini synthesises the KB results with its own knowledge and returns a detailed, actionable answer

---

## 🔧 Tech Stack

- **[LangChain](https://langchain.com)** — agent framework and tool use
- **[Gemini 2.5 Flash](https://aistudio.google.com)** — LLM
- **[Flask](https://flask.palletsprojects.com)** — web server
- **Python 3.12**
