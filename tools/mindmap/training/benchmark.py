"""Time complete self-selected rollouts with warm weights and three embedding-cache conditions."""
import argparse
import hashlib
import math
from pathlib import Path
import platform
import statistics
import time

import torch

from .encoding import EmbeddingCache
from .evaluate import (PROTOCOL,adjacency,checkpoint,digest,load_cases,name,read,read_lock,
                       run_search,save,variants)
from .policy import load_policy


def timed(device, fn, *args):
    if device.startswith("cuda"):
        torch.cuda.synchronize(device)
    start = time.perf_counter_ns()
    value = fn(*args)
    if device.startswith("cuda"):
        torch.cuda.synchronize(device)
    return value, (time.perf_counter_ns()-start)/1e6


def distribution(values):
    ordered = sorted(values)
    return {"n":len(ordered),"mean_ms":statistics.fmean(ordered),
            "p95_ms":ordered[math.ceil(0.95*len(ordered))-1]}


def plan_cases(root, protocol):
    cases = load_cases(root,"test")
    salt = protocol["evaluation_sampling_salt"]
    ordered = sorted(cases,key=lambda c:hashlib.sha256((salt+"\0"+c.qid).encode()).digest())
    chosen = ordered[:protocol["latency_sample_queries"]]
    return chosen, chosen[:protocol["encoder_latency_sample_queries"]]


def measure_device(root,artifacts,device,locked,cases,cold_cases,protocol):
    torch.set_num_threads(protocol["latency_cpu_threads"])
    cache = EmbeddingCache(artifacts/"embeddings.sqlite",device=device)
    # Disk reads and any missing rows are completed before timing warm-cache rollouts.
    cache.prepare(case.observable for case in cases)
    banks = {case.qid:cache.encode(case.observable) for case in cases}
    timed(device,cache._load)
    load_ms = cache.metrics["model_load_seconds"]*1000
    # First kernel allocations are a one-time cost; exclude them for all policies.
    cache.encode_query_uncached(cases[0].observable,banks[cases[0].qid])
    conditions = {"cached":banks,"query_uncached":{},"all_uncached":{}}
    encoder_time = {}
    for case in cold_cases:
        qid = case.qid
        newq, query_ms = timed(device,cache.encode_query_uncached,case.observable,banks[qid])
        all_new, full_ms = timed(device,cache.encode_uncached,case.observable)
        conditions["query_uncached"][qid] = newq
        conditions["all_uncached"][qid] = all_new
        encoder_time[qid] = {"query_uncached":query_ms,"all_uncached":full_ms}
    graph = {}
    graph_ms = {}
    for condition,views in conditions.items():
        if condition=="query_uncached":
            graph[condition],graph_ms[condition] = graph["cached"],graph_ms["cached"]
            continue
        graph[condition],graph_ms[condition] = {},{}
        for qid,bank in views.items():
            edges,ms = timed(device,adjacency,bank,protocol["graph_degree"])
            graph[condition][qid],graph_ms[condition][qid] = edges,ms
    result = {"device":device,"encoder":{"resident_model_load_ms":load_ms,
            "per_query_ms":encoder_time,
            "query_uncached":distribution([v["query_uncached"] for v in encoder_time.values()]),
            "all_uncached":distribution([v["all_uncached"] for v in encoder_time.values()])},
            "graph_build":{"cached":distribution(list(graph_ms["cached"].values())),
                           "all_uncached":distribution(list(graph_ms["all_uncached"].values()))},
            "variants":{}}
    # Release encoder weights before the small retrieval policies run.
    cache.close()
    if device.startswith("cuda"):
        torch.cuda.empty_cache()
    for kind,steps in variants():
        variant = name(kind,steps)
        seed = locked["representative_seeds"][variant]
        path = checkpoint(artifacts/f"seed_{seed}",kind)
        policy = load_policy(path,device)
        example = cases[0].qid
        warm_graph = graph["cached"][example] if kind=="B_graph" else None
        for _ in range(2):
            timed(device,run_search,policy,banks[example],steps,warm_graph)
        row = {"seed":int(seed),"parameters":policy.parameter_count,"checkpoint_bytes":path.stat().st_size}
        for condition,views in conditions.items():
            durations,read_counts = [],[]
            for _ in range(protocol["latency_repetitions"]):
                for qid,bank in views.items():
                    edges = graph[condition][qid] if kind=="B_graph" else None
                    trajectory,ms = timed(device,run_search,policy,bank,steps,edges)
                    if condition!="cached":
                        ms += encoder_time[qid][condition]
                    if kind=="B_graph" and condition=="all_uncached":
                        ms += graph_ms[condition][qid]
                    durations.append(ms)
                    read_counts.append(len(trajectory[0]))
            row[condition] = {**distribution(durations),"queries":len(views),"mean_reads":statistics.fmean(read_counts)}
        result["variants"][variant] = row
    return result


def benchmark(root,artifacts,devices):
    protocol = read(PROTOCOL)
    locked = read_lock(artifacts,root)
    cases,cold_cases = plan_cases(root,protocol)
    result = {"dataset":root.name,"split":"test","protocol_sha256":digest(PROTOCOL),
              "validation_lock_sha256":digest(artifacts/"evaluation"/"validation_selection.json"),
              "cached_query_ids":[c.qid for c in cases],"encoding_query_ids":[c.qid for c in cold_cases],
              "representative_seeds":locked["representative_seeds"],"cpu_threads":protocol["latency_cpu_threads"],
              "repetitions":protocol["latency_repetitions"],"p95_method":"empirical nearest rank",
              "hardware":{"cpu":platform.processor(),"torch":str(torch.__version__),
                          "gpu":torch.cuda.get_device_name(0) if torch.cuda.is_available() else None},
              "timing":"Complete policy-only rollouts start from empty history. Cached search excludes encoder and "
              "graph construction. On the nested cold subset each device freshly encodes each question/context "
              "once per condition; its measured time is added to each repeated policy rollout using those actual "
              "new vectors. Full cold additionally recomputes all candidate embeddings and, for B_graph, adjacency. "
              "Warm Qwen and policy weights; one-time load reported separately. CUDA synchronized before and after "
              "every timed call. Banks are packed on CPU and transferred by each policy as in the inference API.",
              "devices":{}}
    for device in devices:
        if device.startswith("cuda") and not torch.cuda.is_available():
            raise RuntimeError("CUDA was requested but is unavailable in this interpreter")
        result["devices"][device] = measure_device(root,artifacts,device,locked,cases,cold_cases,protocol)
        print(root.name,device,len(cases),len(cold_cases),"done",flush=True)
    save(artifacts/"evaluation"/"latency.json",result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--artifacts",type=Path,required=True)
    p.add_argument("--devices",nargs="+",default=["cpu","cuda"] if torch.cuda.is_available() else ["cpu"])
    args = p.parse_args()
    benchmark(args.data,args.artifacts,args.devices)


if __name__ == "__main__":
    main()
