import os
from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.tools import tool
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from knowledge_base import search_knowledge_base

load_dotenv()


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
    return AgentExecutor(agent=agent, tools=tools, verbose=True, max_iterations=3)


def main():
    print("=== Data Engineering Support Agent ===")
    print("Ask about Snowflake, Spark, or ETL problems. Type 'quit' to exit.\n")

    agent_executor = build_agent()

    while True:
        try:
            question = input("Your question: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if not question:
            continue
        if question.lower() in ("quit", "exit", "q"):
            print("Exiting.")
            break

        print()
        result = agent_executor.invoke({"input": question})
        print("\n" + "=" * 60)
        print("ANSWER:")
        print(result["output"])
        print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
