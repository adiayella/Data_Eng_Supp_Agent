"""python -m gmail_oauth  → http://localhost:8770"""
import uvicorn

if __name__ == "__main__":
    uvicorn.run("gmail_oauth.api:app", host="127.0.0.1", port=8770)
