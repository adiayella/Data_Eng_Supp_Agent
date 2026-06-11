import os
from flask import Flask, render_template, request, jsonify
from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.tools import tool
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from knowledge_base import search_knowledge_base

load_dotenv()

app = Flask(__name__)


@tool
def search_data_engineering_kb(query: str) -> str:
    """
    Search the data engineering knowledge base for solutions to Snowflake,
    Spark, or ETL problems. Input should be a description of the error or issue.
    """
    results = search_knowledge_base(query)
    if not results:
        return "No relevant entries found in the knowledge base for this query."
    formatted = []
    for r in results:
        formatted.append(
            f"[{r['category'].upper()} - {r['id']}]\n"
            f"Problem: {r['problem']}\n"
            f"Solution: {r['solution']}"
        )
    return "\n\n---\n\n".join(formatted)


SYSTEM_PROMPT = """You are a senior data engineering support specialist with deep expertise in:
- Snowflake (SQL, performance tuning, cost optimization, data loading)
- Apache Spark (PySpark, optimization, memory management, streaming)
- ETL pipelines (design patterns, debugging, data quality)

When a user asks about a data engineering problem:
1. Use the search_data_engineering_kb tool to find relevant solutions from the knowledge base.
2. Synthesize the retrieved information with your own expertise to give a clear, actionable answer.
3. Always include specific steps, SQL/code snippets where helpful, and explain WHY something works.
4. If the knowledge base has no match, still answer using your expertise and say so.
5. Keep answers practical — the user is likely debugging a live issue.

Be direct and technical. Skip pleasantries. Prioritize actionable fixes over theory."""


def build_agent() -> AgentExecutor:
    llm = ChatGoogleGenerativeAI(
        model="gemini-2.5-flash",
        google_api_key=os.environ["GOOGLE_API_KEY"],
        temperature=0.2,
    )
    tools = [search_data_engineering_kb]
    prompt = ChatPromptTemplate.from_messages([
        ("system", SYSTEM_PROMPT),
        ("human", "{input}"),
        MessagesPlaceholder(variable_name="agent_scratchpad"),
    ])
    agent = create_tool_calling_agent(llm, tools, prompt)
    return AgentExecutor(agent=agent, tools=tools, verbose=False, max_iterations=3)


agent_executor = build_agent()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/ask", methods=["POST"])
def ask():
    data = request.get_json()
    question = (data or {}).get("question", "").strip()
    if not question:
        return jsonify({"error": "No question provided."}), 400
    try:
        result = agent_executor.invoke({"input": question})
        return jsonify({"answer": result["output"]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    app.run(debug=True, port=8080)
