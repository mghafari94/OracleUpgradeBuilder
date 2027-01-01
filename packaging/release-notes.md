New step "Remove Multimedia leftovers" (before Validate).

- 19c has no Oracle Multimedia. The step drops the ORD*/SI_* public synonyms left in a PDB with no target and no counterpart in CDB$ROOT.
- It stops without dropping if an application column or object uses Multimedia, and warns about application code that names it.
- Nothing is changed where the ORDSYS user exists.
- Application code errors (for example a procedure that refers to a missing table) are not changed by the tool.
