job_queue_processes is saved, set to 0 for the upgrade and put back afterwards.

- Primary: new step "Save job_queue_processes and set it to 0" before the upgrade, and "Put job_queue_processes back" after the application test.
- Primary "Way back" also puts the saved value back.
- Test copy: new optional step that puts the value back. open_links stays 0.
