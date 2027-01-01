Download the `.exe` file and run it. One file, nothing else to install.

- Fix: the Finish step stopped with "CRS-0245: User doesn't have enough privilege" when moving the Oracle Restart registration. The program now reads the resource with root, tries its owner and the Grid user, and as the last way gives the database user rights on that one resource for the change and takes them away again.
- The Oracle Restart part is tested with stubs only: there is no Grid Infrastructure in the test lab.
