# Compatibility Matrix

| Plugin Release | Minimum NetBox Version | Maximum NetBox Version |
|----------------|------------------------|------------------------|
| 1.0.4          | 4.6.0                  | 4.7.6                  |
| 1.0.3.2        | 4.6.0                  | 4.7.6                  |
| 1.0.3          | 4.6.0                  | 4.7.6                  |
| 1.0.2          | 4.6.0                  | 4.7.6                  |
| 1.0.1          | 4.6.0                  | 4.6.x                  |

These limits match the plugin configuration. Reported test version ranges and
source inventory sizes are listed in [README.md](README.md). They do not mean
that every version or every device was tested in a single synchronization job.

Releases 1.0.2 and 1.0.3 passed regression tests on NetBox 4.6.5 and 4.7.6:

| NetBox | Docker release | Automated tests | Smoke tests |
|--------|----------------|-----------------|-------------|
| 4.6.5  | 5.0.2          | 184             | 12          |
| 4.7.6  | 5.1.2          | 184             | 12          |

Additional checks covered a fresh 4.7.6 installation, an upgrade from 4.6.5,
cached Apply and Revert for all three platforms, interface relationships,
and background jobs. On 4.7.6, 66 additional integration checks and 33 browser
scenarios passed. Cisco API responses were simulated for the automated job
tests; these checks do not confirm access to real Cisco controllers.

The Primary MAC and Revert fixes apply to both NetBox 4.6 and 4.7. They fix
plugin errors and are not changes required only by NetBox 4.7.

Existing breakout channel settings are preserved. Automatic discovery of
breakout channel relationships is not implemented.

Release 1.0.3 preserves Quick Search when enabling devices and returning from
bulk Refresh or Apply. The search text, other URL filters, sorting, and device
selection are kept on all three platform lists.
Quick Search was checked on both versions, including clearing the field,
special characters, and searching from the second page.
