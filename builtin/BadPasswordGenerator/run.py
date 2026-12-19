from json import loads
from pathlib import Path
from random import choices, choice

ai = loads((Path(__file__).resolve().parent / "ai.json").read_text(encoding="utf-8"))

def generate_password(length):
    token = "<START>"
    lenght = length
    password = ""
    for _ in range(lenght):
        if token not in ai:
            token = choice(list(ai.keys()))
        next_tokens = ai[token]
        token = choices(list(next_tokens.keys()),weights=next_tokens.values())[0]
        password += token
    return password