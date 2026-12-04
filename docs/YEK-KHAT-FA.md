# یک خط

آرشیو در `~/lat-audit` باز نشده. تایپ `cd` پوشه را عوض می‌کند ولی **فایل نمی‌آورد**.

## کل کار، یک خط

```
cd ~/lat-audit; rm -f a.tgz; curl -sSLo a.tgz --retry 3 https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/3afb571ae9a13ea3d6549203144f14721fcb8d9e; tar -xzf a.tgz --strip-components=1; sh ./versions
```

اگر `tapeoff  هست` دیدی، `sh ./tapeoff --logs-dir ~/trade-mcp-live/logs` بزن.

اگر همان `No such file` آمد، فقط این را بفرست:

```
ls -l
```
