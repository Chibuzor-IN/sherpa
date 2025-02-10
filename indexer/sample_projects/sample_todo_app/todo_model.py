import json
import os

DATA_FILE = "tasks.json"

def load_tasks():
    """
    Load the list of tasks from the JSON file.
    If the file doesn't exist, returns an empty list.
    """
    if not os.path.exists(DATA_FILE):
        return []
    with open(DATA_FILE, "r") as f:
        return json.load(f)

def save_tasks(tasks):
    """
    Save the list of tasks to the JSON file.
    """
    with open(DATA_FILE, "w") as f:
        json.dump(tasks, f, indent=2)
