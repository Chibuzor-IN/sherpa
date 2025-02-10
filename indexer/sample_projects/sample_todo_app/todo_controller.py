from todo_model import load_tasks, save_tasks

def add_task(description):
    """
    Adds a new task with the provided description.
    """
    tasks = load_tasks()
    tasks.append({"description": description, "done": False})
    save_tasks(tasks)
    print(f"Task added: {description}")

def list_tasks():
    """
    Prints the list of tasks with their index and status.
    """
    tasks = load_tasks()
    if not tasks:
        print("No tasks found.")
        return
    
    for idx, task in enumerate(tasks, 1):
        status = "✓" if task["done"] else " "
        print(f"{idx}. [{status}] {task['description']}")

def mark_task_done(index):
    """
    Marks the task at the given index (1-based) as done.
    """
    tasks = load_tasks()
    if index < 1 or index > len(tasks):
        print("Invalid task index.")
        return
    
    tasks[index - 1]["done"] = True
    save_tasks(tasks)
    print(f"Task {index} marked as done.")

def remove_task(index):
    """
    Removes the task at the given index (1-based).
    """
    tasks = load_tasks()
    if index < 1 or index > len(tasks):
        print("Invalid task index.")
        return
    
    removed = tasks.pop(index - 1)
    save_tasks(tasks)
    print(f"Removed task: {removed['description']}")
