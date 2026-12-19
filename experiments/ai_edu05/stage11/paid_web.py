"""Run the local fictional student/teacher workbench with the stage-wide ledger."""
import argparse
import os
from pathlib import Path

from packages.core.config import ROOT
from packages.llm.programming_structured import StructuredOpenAI
from scripts.programming_workbench import serve
from .budget import RequestLedger, exclusive, settings


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir",type=Path,required=True)
    parser.add_argument("--port",type=int,default=18749)
    args=parser.parse_args()
    os.umask(0o077)
    ledger=ROOT.parents[1]/"05_实验与评测"/"第十一阶段_研究验收"/"本地受控"/"DeepSeek账本.sqlite"
    ledger.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    args.state_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    database=args.state_dir.resolve()/"workbench.sqlite"
    if database.exists():
        parser.error("请用新的目录，避免把以前的会话接入真模型")
    with exclusive(ledger.with_suffix(".lock")):
        config=settings()
        model=StructuredOpenAI(config)
        budget=RequestLedger(config,ledger,"development")
        serve(database,args.port,True,model_factory=lambda:(model,budget))


if __name__=="__main__":
    main()
