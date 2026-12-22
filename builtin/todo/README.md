# DodoTodo

A personal task planner with projects, sections, priorities, labels and recurring dates. Each signed-in DodoStack account has its own tasks and organization.

## Get started

1. As an owner, install **DodoTodo** from **Admin → Service Store**.
2. Open the workspace card and expand **Add task** in Inbox.
3. Enter a task, optionally choose a date, priority or project, and save it.
4. Mark tasks complete as you work. Use Today and Upcoming to plan dated tasks.

## Organize your work

Group tasks into projects and sections, use labels to connect related work, and save filters for views you revisit. Break larger tasks into subtasks; subtasks share their parent's project and section.

Recurring tasks advance to their next date when completed. Calendar-based recurrence keeps its original day anchor, and the next date advances past today. Clearing completed tasks removes completed records, so keep anything you still need.

## Administration and data

The owner can enable, disable or restrict DodoTodo using **Visibility** in Service Store. **All members** allows each signed-in member to use their own planner; **Admins only** limits access to owners and administrators with this service's permission.

Tasks, projects, sections, labels and recurrence settings are stored in the installed service's `instance/todos.sqlite3`. Include service data and shared workspace accounts in backups. Updating through Service Store preserves manifest-declared data paths.

Run the workspace from its root with `.venv/bin/python server.py`.
