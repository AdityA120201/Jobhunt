Drop official visa-sponsor lists here as CSV files named by country.
Any employer on the list is labelled "Likely sponsors" for jobs in that country.

  USA.csv     USCIS H-1B Employer Data Hub export
              (uscis.gov > Tools > Reports and Studies > H-1B Employer Data Hub)
  UK.csv      Register of licensed sponsors: workers
              (gov.uk/government/publications/register-of-licensed-sponsors-workers)
  Canada.csv  Positive LMIA employers list (open.canada.ca, search "LMIA employers")

The loader looks for the first column whose header mentions employer,
organisation or organization, so the official downloads work as they are.
