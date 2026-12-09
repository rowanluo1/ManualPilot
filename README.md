# ManualPilot

ManualPilot 是一个工业设备手册问答 Agent。它可以检索手册、查看 PDF 原页，在型号不明确时向用户追问，并给出带引用的回答。

## 本地体验

需要 Python 3.11。安装依赖需要联网，内置演示可以离线运行，无需密钥。

```powershell
python -m venv .venv
& '.venv/Scripts/python.exe' -m pip install -c requirements-0.4.1.lock.txt '.[app]'
& '.venv/Scripts/python.exe' -m manualpilot.app_cli walkthrough --data-dir ./data
& '.venv/Scripts/python.exe' -m manualpilot.app_cli serve --data-dir ./data --port 18080
```

打开 [本地工作台](http://127.0.0.1:18080/workbench)，在「演示」中选择缺少型号后继续调查的案例，展开执行记录并点击引文查看原页。演示使用虚构设备和固定脚本。上传、索引、搜索和 PDF 浏览由实际本地服务执行。

## 工作流

- **Agent**　LangGraph 组织决策与执行。可选动作包括 BM25 搜索、读取原页、追问、回答和拒答。SQLite 保存任务和事件，用户补充型号后可以继续原任务。
- **证据装配**　可选逐块必要性判断与最小修补。系统从按排名装配的结果出发，尝试用判为必需的片段替换非必需片段，保护已选必需片段，装入失败则回滚。
- **检索与引用**　支持上传可提取文本的 PDF，保存页号及字符区间，并在界面核对引用。引用支持文本定位，结论的参数、型号和条件仍需结合原页核对。
- **本地重排**　提供可选 MiniLM 推理接口和滑窗推理脚本。使用自己准备的兼容权重及模型运行环境，通过 MANUALPILOT_RERANK_PYTHON、MANUALPILOT_RERANK_SCRIPT、MANUALPILOT_RERANK_MODEL 配置。默认使用 BM25。
- **真实问答**　如需启用，先在当前进程环境设置 DEEPSEEK_API_KEY，再给 serve 添加 --enable-live。启用后可能产生 API 费用。

这是单用户本地应用。GitHub 仓库提供应用源码、自编演示和离线测试。模型权重、厂家原始手册、论文语料、任务记录与密钥保存在各自的本地环境。

## 离线测试

```powershell
& '.venv/Scripts/python.exe' -m unittest discover -s tests -v
```
