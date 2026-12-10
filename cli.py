"""Use the RideCare agent from the terminal.

    python cli.py "Who still needs a ride home today?"
    python cli.py            (interactive: type 'quit' to stop)
"""
import sys

import agent


def ask(message, history):
    try:
        result = agent.run_agent(message, history)
    except agent.MissingKeyError:
        print("The AI key is missing. Copy .env.example to .env and add your GEMINI_API_KEY.")
        sys.exit(1)
    except agent.AIServiceError as e:
        print(f"AI service problem: {e}")
        return None
    tools_used = ", ".join(t["name"] for t in result["tools_used"])
    if tools_used:
        print(f"  [tools: {tools_used}]")
    print(result["reply"])
    return result["reply"]


def main():
    if len(sys.argv) > 1:
        ask(" ".join(sys.argv[1:]), [])
        return
    print("RideCare Coordinator. Type a question, or 'quit' to stop.")
    history = []
    while True:
        try:
            message = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if message.lower() in ("quit", "exit", "q"):
            break
        if not message:
            continue
        reply = ask(message, history)
        if reply:
            history += [{"role": "user", "text": message}, {"role": "assistant", "text": reply}]


if __name__ == "__main__":
    main()
