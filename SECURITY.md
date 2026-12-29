# Security Policy

## Reporting a Vulnerability

If you believe you have found a security vulnerability in Thread, we encourage you to let us know right away. We will investigate all reports and do our best to quickly fix the problem.

To report a vulnerability, please follow these steps:

1. **Email us:** Send an email to [contact@arachne.digital](mailto:contact@arachne.digital) with the subject line "Security Vulnerability Report".
2. **Provide details:** Include as much information as possible about the vulnerability. This should include:
    - A detailed description of the vulnerability.
    - Steps to reproduce the vulnerability.
    - Potential impact and severity of the vulnerability.
    - Any possible mitigations or workarounds.
3. **Please do not disclose publicly:** Please do not disclose the vulnerability publicly until we have had a chance to address it. We will work with you to ensure we understand the issue and provide a fix.

## Handling of Vulnerabilities

Once a vulnerability is reported, we follow these steps:

1. **Acknowledgment:** We will acknowledge receipt of your report.
2. **Investigation:** Our team will investigate the report and determine the severity and impact of the vulnerability.
3. **Resolution:** We will work to fix the vulnerability as quickly as possible. You will be notified when the issue is resolved, and we may ask you to verify the fix.
4. **Disclosure:** After the vulnerability is fixed, we will publicly disclose the details of the vulnerability and the fix. We will give credit to the reporter unless they wish to remain anonymous.

## Supported Versions

We currently support and maintain the following versions of Thread:

| Version | Supported          |
| ------- | ------------------ |
| 1.x     | :white_check_mark: |
| < 1.x   | :x:                |

Actually, there is only one version of Thread currently and it is supported! This will be filled out as more versions are released.

## Security Updates

Security updates will be released as necessary, and users will be notified via our release notes and security advisories.

## Security Best Practices

To help keep your installation of Thread secure, we recommend the following best practices:

- **Regular Updates:** Keep Thread and all dependencies up to date.
- **Access Controls:** Limit access to your Thread instance to only those who need it.

Thank you for helping us keep Thread secure!

## Secret scan

Every pull request is checked by [Gitleaks](https://github.com/gitleaks/gitleaks) for passwords, keys, and the addresses
of real servers and databases. It looks at every commit on the branch, including anything added and then removed. The
log shows only a count. The check looks for a plain IP address only in scripts and settings files such as `.sh` and
`.yml`, so check other files, including documents, Python, JavaScript, HTML and JSON, yourself. To see what it found, run
version 8.30.0 on your own computer:

```bash
GIT_ATTR_SOURCE=4b825dc642cb6eb9a060e54bf8d69288fbee4904 \
  gitleaks git . --log-opts="--diff-merges=remerge HEAD" --ignore-gitleaks-allow --redact=100 --verbose
```

Use Git 2.43 or later. If a line is marked `ERR`, the scan didn't finish, even if it says "no leaks found".

- **A real password or key:** replace it at the service it belongs to straight away. This repository is public, so
  treat it as already seen. Then report it by email as described above, not in an issue or pull request.
- **The address of a real server or database** (a rule starting `address-`): take it out, and read it from a setting
  instead. If it's ours, report it by email as described above.
- **A made-up value, or an address that isn't sensitive:** use `db.example.com` or `203.0.113.10` if any address would do.
  Otherwise add its fingerprint from the output to `.gitleaksignore`, with a comment on the line above saying what it is.
  A comment on the same line stops the fingerprint working. Leave out the commit ID at the start, because merging can
  change it: `docs/example.md:address-login-at-ip-address:12`, not
  `1a2b3c...:docs/example.md:address-login-at-ip-address:12`. If the line has moved since, list its current number too.
  The scan then ignores anything the same rule finds on that line of that file, even a different value added later, so
  check changes to that line yourself.

The check keeps failing while the value is in the branch's commits. For a made-up value, listing the fingerprint clears
it. For a real one, a maintainer decides how to clear it.

The scan also misses text saved as UTF-16, binary files, and anything in a commit message or a pull request's text. It
skips some files completely, including SVG images, lock files such as `package-lock.json`, and jQuery and Bootstrap
files, so check those yourself.
