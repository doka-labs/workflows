# Measured TRX files

Each file was written by the test runner named below on .NET SDK 10.0.404,
from a probe test class with a passing test and skipped tests. Paths, user and
host names are replaced by `/work` and `runner`; nothing else is changed.

| File | Producer | Command | Used by |
| --- | --- | --- | --- |
| `xunit-v3-vstest.trx` | xunit.v3 4.0.3, xunit.runner.visualstudio 4.0.1, Microsoft.NET.Test.Sdk 18.12.0 | `dotnet test --logger "trx;LogFileName=vstest.trx"` | NestedSet, Graph |
| `xunit-v3-mtp.trx` | xunit.v3 4.0.3 on the Microsoft Testing Platform | `dotnet test --report-xunit-trx --report-xunit-trx-filename mtp.trx` | Tabular, MySql 11.x |
| `xunit-v2-vstest.trx` | xunit 2.9.3, xunit.runner.visualstudio 4.0.1, Microsoft.NET.Test.Sdk 18.12.0 | `dotnet test --logger trx --collect:"XPlat Code Coverage"` | SafeMigrations, MySql 10.x |
| `xunit-v2-vstest-theory.trx` | xunit 2.9.3, xunit.runner.visualstudio 4.0.2, Microsoft.NET.Test.Sdk 18.12.0 | `dotnet test --logger "trx;LogFileName=unit.trx" --collect:"XPlat Code Coverage"` | MySql 10.x |

`xunit-v2-vstest-theory.trx` is an excerpt of the unit test results of
MySql 10.x: one theory whose data rows are not enumerated at discovery, with
its test definition, its two results and their entries; the counters of the
summary are reduced to these two results. The adapter writes one test
definition for such a theory and one result per data row, so both results
carry the same test ID.
