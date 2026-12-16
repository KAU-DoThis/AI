"""Recover a single missing outer JSON brace without changing any model-produced field."""
import argparse
import json

from jsonschema import Draft202012Validator

if __package__:
    from .provider import Provider
    from .release import dump, read, sha
    from .v2_review import CONFIG, ROOT, digest, review_user
else:
    from provider import Provider
    from release import dump, read, sha
    from v2_review import CONFIG, ROOT, digest, review_user


def closed_response(root,stage,key,prompt,schema,cap,cfg,*,register=False):
    model=cfg["models"][stage]
    request={"model":model,"prompt":prompt,"stream":False,"think":False,"format":schema,
             "options":{"seed":cfg["seed"],"temperature":cfg["temperatures"][stage],
                        "num_ctx":cfg["context_window"],"num_predict":cap}}
    signature=digest([stage,key,cfg["model_digests"][model],request])
    receipt=root/"format_recovery"/f"{signature}.json"
    if not register and not receipt.exists():
        return None
    for log in sorted((root/"cache"/"responses").glob(f"{signature}.failed-*.json")):
        failure=read(log)
        output=failure["response"]
        if (failure["request"]!=request or output.get("model")!=model or not output.get("done")
                or output.get("done_reason")!="length" or output.get("eval_count")!=cap):
            continue
        try:
            raw=output["response"]
            value=json.loads(raw+"}")
        except (TypeError,KeyError,ValueError):
            continue
        if not Draft202012Validator(schema).is_valid(value):
            continue
        event={"key":key,"signature":signature,"failed_file":log.name,"failed_sha256":sha(log),
               "operation":"append exactly one final outer }","result_sha256":digest(value),
               "model":model,"model_digest":cfg["model_digests"][model],"max_output_tokens":cap}
        if register and not receipt.exists():
            receipt.parent.mkdir(parents=True,exist_ok=True)
            dump(receipt,event)
        if read(receipt)!=event:
            raise ValueError(f"{key}: actual malformed response changed")
        return value,{log.name:sha(log),"format_recovery/"+receipt.name:sha(receipt)}
    if receipt.exists():
        raise ValueError(f"{key}: cannot reproduce stored one-brace syntax recovery")
    return None


class SyntaxProvider:
    def __init__(self,root,cfg):
        self.base=Provider(root,cfg)
        self.root,self.cfg,self.models=root,cfg["provider"],self.base.models

    def call(self,stage,key,prompt,*,schema,max_tokens):
        found=closed_response(self.root,stage,key,prompt,schema,max_tokens,self.cfg,register=True)
        if found is not None:
            return found[0]
        return self.base.call(stage,key,prompt,schema=schema,max_tokens=max_tokens)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--users",nargs="+",required=True)
    args=cli.parse_args()
    cfg=read(CONFIG)
    provider=SyntaxProvider(ROOT,cfg)
    for meta in read(ROOT/"split_manifest.json")["users"]:
        if meta["user_id"] in args.users:
            review_user(provider,ROOT,meta,cfg)
            print(meta["user_id"],flush=True)
