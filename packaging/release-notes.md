# 3.14.0

Invalid objects are compared automatically.

- The AutoUpgrade analyze / upgrade (or DBUA) steps save the list of invalid objects while the database is on 12.2.
- **Validate** recompiles and then lists only the objects that became invalid, with the first compile error of each.
- A database upgraded before this version: the new step reads the list from the primary (still 12.2).
