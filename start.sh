# if .venv does not exist, create it
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi

if [ ! -f ".env" ]; then
    cp .env.example .env
fi

# activate the virtual environment
source .venv/bin/activate

pip install -r requirements.txt

python server.py