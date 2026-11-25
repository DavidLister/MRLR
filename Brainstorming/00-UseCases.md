# Use Cases

1. Validating logs against recipe
2. Extracting growth rate data from reflectance data
3. Extracting other data, such as roughing time and LT GaN etching rate from reflectance data.
4. Being able to query a directory (or database) filled with processed recipes/logs/reflectance to answer question about which recipes to use for future projects.
5. Create a recipe-building tool that can use data from past runs to get good initial process conditions
6. Integrate various design of experiment tools/analysis. Tagichi arrays, bayesian optimization, etc.
7. Extract data on reagent usage to predict maintenance cycles.
8. Create an abstract process description based on the Z-stack that could be transferred between different machines (from different companies).
9. A way to extract data to support research or deeper analysis. Eg determining the partial pressures or estimating the chemical potentials during a certain type of deposition across many experiments. 

Scope (2026-11-25): MRLR provides the structures and joins all of these use;
the analysis in 2, 3, 5, 6, 7 and 9 lives in other tools (Spec 00 §0).
