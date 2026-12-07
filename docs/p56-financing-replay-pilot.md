# 4.3 融资链规则样本

使用本地原始 PDF，按 [样本清单](p56-financing-pilot.json) 核对哈希、股票及公告公开日期。已有公告使用数据库的公开日期；未关联的历史季报和两份试点 PDF 使用清单中核验过的公开日期，并与 PDF 首页日期交叉检查。命令从项目根目录执行，只读本地数据库，不调用模型：

```bash
backend/.venv/bin/python scripts/replay_financing.py
```

## 实跑验收

| 截至日期 | 样本 | 预期及实跑结果 |
|---|---|---|
| 2026-09-24 | MEK | 尚未披露，不生成融资记录。 |
| 2026-09-25 | MEK #110，第 1 页 | 获认购承诺，A$0.10/股；第一批 329,815,836 股，第二批 94,184,164 股仍待股东批准。 |
| 2026-09-29 | BMN #36，第 1 页 | 施工用语 placement 不属于证券配售，不生成融资记录。 |
| 2026-09-30 | MEK #110，第 2 页 | 日期只是第一批预计结算时间，不升级为到账或发行。 |
| 2026-10-01 | MEK #106，第 1 页 | 第一批股数完全一致，且同为 ASX Listing Rule 7.1；匹配同一交易的唯一第一批，更新为股份已发行。第二批和到账状态均不变。 |
| 2026-10-28 / 29 | MEK [季报](https://www.listcorp.com/asx/mek/meeka-metals-limited/news/quarterly-activities-appendix-5b-cash-flow-report-3429135.html) #269，第 8 页 | 28 日仍未确认；29 日季报披露第一批当季收到净款 A$30,000,000，整体变为部分确认。报告期末和披露日不同，不回填到账日期。 |
| 2026-11-05 | HAS #211，第 1 页 | Appendix 3B 拟发行记录，不推断已发行或到账。 |
| 2026-11-23 / 24 | MEK [股东大会决议](https://www.listcorp.com/asx/mek/meeka-metals-limited/news/results-of-meeting-3441671.html) #218，第 2 页 | 23 日仍待批准；24 日第 6 项决议通过，第二批可发行，但尚未确认已发行。 |
| 2026-11-30 / 12-01 | MEK [发行公告](https://www.listcorp.com/asx/mek/meeka-metals-limited/news/completion-of-tranche-2-placement-and-cleansing-notice-3445625.html) 6A1358273，第 1 页；[Appendix 2A](https://www.listcorp.com/asx/mek/meeka-metals-limited/news/application-for-quotation-of-securities-mek-3445622.html) 6A1358271，第 1、3、5 页 | 11 月 30 日仍只确认获批；12 月 1 日确认第二批实际发行 94,184,164 股。2A 回指 9 月 25 日的配售申报，股数和批次一致。 |
| 2026-12-04 | MEK | 两批都确认发行；只有第一批有明确净到账披露。第二批仍为未确认，不等于没有到账。 |

该试点只处理所列公告格式。首批发行保留原有 30 日匹配边界；对明确需要股东批准的后续批次，试点使用 120 日候选范围，并要求先有对应批次通过的决议，再由实际发行公告及同日 2A 的原申报日期、股数、批次共同确认。没有唯一匹配，不更新状态。这两个窗口不是交易完成的法定时限。

到账只认明确的已收款措辞，预定结算日、股东批准、股份已发行和「现金对价」都不等于已收款。12 月两份 PDF 放在本地 `data/evidence/pilot/MEK/`，未导入正式数据库。该规则只用于独立样本回放，未接入 P05/P06 正式输出。

原规则在其他发行人公告上的实跑见 [跨公司融资基线](p56-financing-cross-company-baseline.md)。
