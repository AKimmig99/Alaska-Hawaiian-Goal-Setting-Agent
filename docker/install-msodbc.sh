#!/bin/sh
# Installs Microsoft ODBC Driver 18 for SQL Server and unixODBC on Debian 13 from Microsoft's signed apt repository, at pinned versions.
# Used by the app Dockerfile and by scripts/mssql-test.Dockerfile, so the tests and production run the same driver.
#
# Supply chain: the repository's signing key is downloaded over TLS and its FINGERPRINT is checked against the one pinned here before it is
# trusted; apt then verifies every package against that key. curl and gnupg are removed again, and so are the apt source and key, so
# nothing in the image can fetch from that repository later. Bump MSODBC_VERSION/UNIXODBC_VERSION (build args) with a Trivy re-run.
set -eu
MSODBC_VERSION="${MSODBC_VERSION:?}"
UNIXODBC_VERSION="${UNIXODBC_VERSION:?}"
MS_KEY_FPR="AA86F75E427A19DD33346403EE4D7792F748182B"  # Microsoft's repository signing key for Debian 13 (published as microsoft-2025.asc; the older microsoft.asc key no longer signs it)

apt-get update
apt-get install -y --no-install-recommends curl gnupg ca-certificates
curl -fsSL https://packages.microsoft.com/keys/microsoft-2025.asc -o /tmp/microsoft.asc
case " $(gpg --show-keys --with-colons /tmp/microsoft.asc | awk -F: '/^fpr/ {print $10}' | tr '\n' ' ')" in
  *" $MS_KEY_FPR "*) ;;
  *) echo "install-msodbc: the repository key's fingerprint is not the pinned one" >&2; exit 1 ;;
esac
gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg /tmp/microsoft.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/debian/13/prod trixie main" \
  > /etc/apt/sources.list.d/mssql-release.list
apt-get update
# libgssapi-krb5-2: the driver links it but its package only recommends it (and we install without recommends).
ACCEPT_EULA=Y apt-get install -y --no-install-recommends "msodbcsql18=$MSODBC_VERSION" "unixodbc=$UNIXODBC_VERSION" libgssapi-krb5-2
apt-get purge -y --auto-remove curl gnupg
rm -rf /var/lib/apt/lists/* /etc/apt/sources.list.d/mssql-release.list /usr/share/keyrings/microsoft-prod.gpg /tmp/microsoft.asc /root/.gnupg
odbcinst -q -d | grep -q "ODBC Driver 18 for SQL Server"
! ldd /opt/microsoft/msodbcsql18/lib64/libmsodbcsql-18.*.so.* | grep -q "not found"  # every library the driver needs is present
