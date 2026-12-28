# 核心运行文件的 SHA-256 比对

对照的是两个固定提交的 Git 原始字节。研究基线为 `c945ce098d58f080cc18674a1c0f62a78996f7d4`，已验收的公开提交为 `40d2e3e4e76fa42e51b1225a38734da85e98b3ce`（标签 `ai-edu05-final-c945ce0`）。第二轮的文档提交不移动该标签。

| 目录 | 研究文件数 | 公开文件数 | 字节一致 |
| --- | ---: | ---: | ---: |
| `apps/api` | 23 | 23 | 23 |
| `apps/mcp` | 4 | 4 | 4 |
| `packages` | 103 | 103 | 103 |
| `migrations` | 15 | 15 | 15 |
| `deploy/programming-sandbox` | 2 | 2 | 2 |
| 合计 | 147 | 147 | 147 |

研究侧独有、公开侧独有和内容差异均为 **0**。脚本使用 `git ls-tree` 枚举五个目录的已跟踪文件，使用 `git cat-file blob` 读取实际字节，计算字节数与 SHA-256。比较路径全集，包含一致、仅研究侧、仅公开侧、两边均有但内容不同四种判定。哈希不受检出目录、工作区改动、换行转换和文件时间影响。文件范围仅限上表目录。

[逐文件清单](core-files-sha256.csv) · [原始比对输出](raw-comparison.txt) · [核验脚本](verify.py)

## 评审核验

从当前公开仓 `main` 的仓库根目录运行。脚本默认读取公开验收提交对应的 Git 文件字节，文档与脚本位于后续文档提交。

```sh
git clone https://github.com/linx38818-spec/AI_EDU05.git
cd AI_EDU05
git rev-parse 'ai-edu05-final-c945ce0^{commit}'
python3 docs/AI_EDU05/core-integrity/verify.py verify-public
git diff --exit-code ai-edu05-final-c945ce0 HEAD -- apps/api apps/mcp packages migrations deploy/programming-sandbox
```

哈希命令应报告 147 项匹配、0 项差异。最后一条命令用于核对当前交付分支与标签在五个目录仍无差异。macOS 如系统 Git 受 Xcode 许可影响，可在命令中使用本机可运行的 Git，并给脚本传入 `--git /path/to/git`。

持有原始研究仓库的审核者可在公开仓根目录重新计算两边，研发侧和公开侧输出均可重建。用另一个输出路径保留随仓原表。

```sh
python3 docs/AI_EDU05/core-integrity/verify.py compare \
  --research-repo /path/to/research-repo \
  --manifest /tmp/core-files-recomputed.csv
```

公开仓的自校验可以独立确认公开文件、文件集合及其记录的哈希。研究提交和研究侧摘要由项目作者在本地生成。要独立读取和复算研究侧，需要获准访问其 Git 对象。
