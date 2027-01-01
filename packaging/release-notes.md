One combo patch zip can now be given instead of the two Release Update files.

- Files page: new field "Combo patch zip (OJVM + GI Release Update)" with a Clear button.
- When it is filled, the Database and Grid Release Update fields are switched off; they are not asked for and not uploaded.
- The combo zip is copied to the server once and used by both the Grid patch and the 19c software install.
- Without a combo zip nothing changes.
- The job_queue_processes step warns when the value it saved is already 0.
