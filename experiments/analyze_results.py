import argparse
import json
import re
import zipfile

from pathlib import Path
from datetime import datetime

import pandas as pd
import matplotlib

matplotlib.use('Agg')

import matplotlib.pyplot as plt
import numpy as np

APPS = ['cpu', 'memory', 'io']
SCENARIOS = ['baseline', 'hpa1', 'hpa2', 'vpa1', 'vpa2']
LABELS = dict(zip(SCENARIOS, ['Baseline', 'HPA 1', 'HPA 2', 'VPA 1', 'VPA 2']))
STAGES = ['low','medium','high','low_return','recovery']
STAGE_LABELS = ['Baixa','Média','Alta','Retorno','Recuperação']
NAMES = {'cpu':'CPU-bound','memory':'Memory-bound','io':'I/O-bound'}

class Source:
    def __init__(self, path):
        self.path = Path(path)
        self.zip = zipfile.ZipFile(path) if self.path.is_file() else None
        if self.zip:
            self.names = {x.replace('\\','/'):x for x in self.zip.namelist()}
            roots = [k[:-len('cpu/baseline/completed.json')] for k in self.names if k.endswith('cpu/baseline/completed.json')]
            if len(roots)!=1: raise ValueError('ZIP deve conter uma única árvore final')
            self.prefix = roots[0]
        elif (self.path/'final').is_dir(): self.path /= 'final'
    def read(self, app, scenario, file):
        name = f'{app}/{scenario}/{file}'
        if self.zip: return self.zip.read(self.names[self.prefix+name]).decode('utf-8-sig')
        return (self.path/name).read_text(encoding='utf-8-sig')

def items(s, key):
    return (s.get(key) or {}).get('items', [])

def qty(value, cpu):
    if value is None: return np.nan
    m = re.fullmatch(r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([a-zA-Z]*)', str(value))
    if not m: raise ValueError(f'Quantidade Kubernetes inválida: {value}')
    v, unit = float(m[1]), m[2]
    factors = {'':1,'n':1e-9,'u':1e-6,'m':1e-3,'k':1e3,'K':1e3,'M':1e6,'G':1e9,'T':1e12,'P':1e15,'E':1e18, **{u+'i':1024**i for i,u in enumerate('KMGTPE',1)}}
    return v*factors[unit]*(1000 if cpu else 1/1024**2)

def epoch(s): return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def stage_at(t, stages):
    return next((s['name'] for s in stages if s['start_s'] <= t < s['end_s']), 'outside')

def latency_stats(q, duration):
    n = len(q); ok = int(q.success.sum()); l=q.latency_ms; good=q.loc[q.success==1,'latency_ms']
    return dict(requests=n, successes=ok, failures=n-ok, failure_pct=100*(n-ok)/n if n else np.nan, rps=n/duration, goodput=ok/duration, mean_ms=l.mean(), p50_ms=l.quantile(.5), p95_ms=l.quantile(.95), p99_ms=l.quantile(.99), success_mean_ms=good.mean(), success_p95_ms=good.quantile(.95))

def analyze(source):
    from io import StringIO
    summary=[]; stages_out=[]; time_out=[]; pods_out=[]; usage_out=[]; ev_out=[]; fail_out=[]; checks=[]
    for app in APPS:
        for scenario in SCENARIOS:
            read=lambda f: source.read(app,scenario,f)
            c=json.loads(read('completed.json')); info=json.loads(read('run_info.json')); profile=json.loads(read('load_profile.json')); finish=json.loads(read('load_finished.json'))['end_epoch']; start=profile['start_epoch']; offset=info['clock_offset_vm_minus_windows_s']; stages=profile['stages']; duration=stages[-1]['end_s']; key=dict(app=app,scenario=scenario); target='poi-'+app
            q=pd.read_csv(StringIO(read('requests.csv'))); stats=pd.read_csv(StringIO(read('locust_stats.csv'))).query("Name == 'Aggregated'").iloc[0]; samples=[json.loads(l) for l in read('kubernetes.jsonl').splitlines() if l.strip()]
            assert len(q)==c['requests']==int(stats['Request Count']) and int((1-q.success).sum())==c['failures']==int(stats['Failure Count']), key
            assert len(samples)==c['samples'] and sum(not s['errors'] for s in samples)==c['valid_samples'], key
            assert not info['smoke'] and profile['app']==app and info['scenario']==scenario and info['planned_duration_s']==duration, key
            assert q.stage.eq(q.elapsed_s.map(lambda t:stage_at(t,stages)).replace('outside','after_test')).all(), key
            checks.append({**key,'requests':len(q),'samples':len(samples),'valid_samples':c['valid_samples'],'offset_s':offset,'actual_duration_s':finish-start,'late_recovery_requests':int(q.stage.eq('recovery').sum()),'after_test_requests':int(q.stage.eq('after_test').sum())})
            # Full-run goodput: full planned 480 s including zero-demand recovery.
            row={**key,**latency_stats(q,duration),'duration_s':duration,'locust_rps':stats['Requests/s'],'locust_p95_ms':stats['95%']}
            for stage in stages:
                group=q[q.stage==stage['name']]; stages_out.append({**key,'stage':stage['name'],'users':stage['users'],'duration_s':stage['end_s']-stage['start_s'],**latency_stats(group,stage['end_s']-stage['start_s'])})
            for (status,error),g in q[q.success==0].groupby(['status','error'],dropna=False): fail_out.append({**key,'status':status,'error':error,'count':len(g)})
            seen_usage=set(); seen_agg=set(); active_uids=set(); autoscaler_uids=set(); all_events={}; run_rows=[]
            for s in samples:
                t=s['epoch']-offset-start
                dep=next((d for d in items(s,'deployments') if d['metadata']['name']==target),None)
                if dep is None: raise ValueError(f'Deployment ausente: {key}')
                current=[p for p in items(s,'pods') if p['metadata'].get('labels',{}).get('app')==target]
                # Exclude terminating pods from resource totals and UID accounting.
                active=[p for p in current if not p['metadata'].get('deletionTimestamp') and p['status'].get('phase') not in ('Failed','Succeeded')]
                active_uids.update(p['metadata']['uid'] for p in active)
                m={p['metadata']['name']:p for p in items(s,'pod_metrics')}
                observed=[]; signatures=[]; pr=[]
                for p in active:
                    name=p['metadata']['name']; uid=p['metadata']['uid']; cont=next(c for c in p['spec']['containers'] if c['name']==app); status=next((x for x in p['status'].get('containerStatuses',[]) if x['name']==app),{}); spec=cont['resources']; actual=status.get('resources',{}); ready=any(x['type']=='Ready' and x['status']=='True' for x in p['status'].get('conditions',[])); a={**key,'t_s':t,'pod':name,'uid':uid,'ready':ready,'restart_count':status.get('restartCount',0)}
                    for k in ['requests','limits']:
                        for res in ['cpu','memory']:
                            unit='m' if res=='cpu' else 'mib'; a[f'{res}_{k}_{unit}']=qty(spec.get(k,{}).get(res),res=='cpu'); a[f'actual_{res}_{k}_{unit}']=qty(actual.get(k,{}).get(res),res=='cpu')
                    pr.append(a); pods_out.append(a)
                    pm=m.get(name); cm=next((x for x in (pm or {}).get('containers',[]) if x['name']==app),None)
                    if cm:
                        mt=epoch(pm['timestamp'])-offset-start
                        # Do not use measurements ending before load start or after test end.
                        if 0<=mt<=duration:
                            sig=(uid,pm['timestamp']); signatures.append(sig); cpu=qty(cm['usage']['cpu'],True); mem=qty(cm['usage']['memory'],False); observed.append((cpu,mem))
                            if sig not in seen_usage:
                                seen_usage.add(sig); usage_out.append({**key,'pod':name,'uid':uid,'measurement_t_s':mt,'observed_t_s':t,'window':pm.get('window'),'cpu_m':cpu,'memory_mib':mem,'stage_at_window_end':stage_at(mt,stages)})
                hpa=next((x for x in items(s,'hpa') if x['spec']['scaleTargetRef']['name']==target),None); vpa=next((x for x in items(s,'vpa') if x['spec']['targetRef']['name']==target),None)
                autoscaler_uids.update(x['metadata']['uid'] for x in (hpa,vpa) if x)
                rec=next((x for x in (vpa or {}).get('status',{}).get('recommendation',{}).get('containerRecommendations',[]) if x['containerName']==app),{}).get('target',{})
                r={**key,'t_s':t,'stage':stage_at(t,stages),'desired_replicas':dep['spec']['replicas'],'ready_replicas':dep['status'].get('readyReplicas',0),'active_pods':len(active),'metrics_pods':len(observed),'full_metrics':bool(active) and len(active)==len(observed),'new_full_metrics':False,'cpu_m':np.nan,'memory_mib':np.nan,'recommend_cpu_m':qty(rec.get('cpu'),True),'recommend_memory_mib':qty(rec.get('memory'),False)}
                # Allocation: use pod spec, not deployment template; actual fields retained separately.
                for field in ['cpu_requests_m','cpu_limits_m','memory_requests_mib','memory_limits_mib']:
                    vals=[x[field] for x in pr]; r[field]=sum(vals) if all(pd.notna(v) for v in vals) else np.nan
                if r['full_metrics']:
                    signature=tuple(sorted(signatures)); r['cpu_m']=sum(x[0] for x in observed); r['memory_mib']=sum(x[1] for x in observed)
                    if signature not in seen_agg: r['new_full_metrics']=True; seen_agg.add(signature)
                run_rows.append(r); time_out.append(r)
                for e in items(s,'events'):
                    last=e.get('lastTimestamp') or e.get('eventTime') or e['metadata'].get('creationTimestamp')
                    if last and start<=epoch(last)-offset<=start+duration+20:
                        all_events[e['metadata']['uid']]=e
            for e in all_events.values():
                obj=e['involvedObject']; uid=obj.get('uid'); name=obj.get('name','')
                if uid not in active_uids|autoscaler_uids and not (obj.get('kind')=='Pod' and name.startswith(target+'-')): continue
                first=e.get('firstTimestamp') or e.get('eventTime') or e['metadata']['creationTimestamp']; last=e.get('lastTimestamp') or e.get('eventTime') or e['metadata']['creationTimestamp']; ev_out.append({**key,'first_t_s':epoch(first)-offset-start,'last_t_s':epoch(last)-offset-start,'object':name,'object_uid':uid,'reason':e['reason'],'message':e.get('message',''),'count':e.get('count',1)})
            ts=pd.DataFrame(run_rows); ts=ts[(ts.t_s>=0)&(ts.t_s<=duration)]; fresh=ts[ts.new_full_metrics]; ev=[e for e in ev_out if e['app']==app and e['scenario']==scenario and e['first_t_s']>=0];
            row.update(max_desired=int(ts.desired_replicas.max()),max_ready=int(ts.ready_replicas.max()),min_ready=int(ts.ready_replicas.min()),unique_active_pods=len(active_uids),vpa_evictions=sum(e['count'] for e in ev if e['reason']=='EvictedPod'),resize_completed=sum(e['count'] for e in ev if e['reason']=='ResizeCompleted'),unique_full_usage=len(fresh),mean_cpu_m=fresh.cpu_m.mean(),peak_cpu_m=fresh.cpu_m.max(),mean_memory_mib=fresh.memory_mib.mean(),peak_memory_mib=fresh.memory_mib.max(),mean_cpu_request_m=ts.cpu_requests_m.mean(),mean_memory_request_mib=ts.memory_requests_mib.mean(),max_cpu_request_m=ts.cpu_requests_m.max(),max_memory_request_mib=ts.memory_requests_mib.max())
            summary.append(row)
    return dict(summary=pd.DataFrame(summary),by_stage=pd.DataFrame(stages_out),timeline=pd.DataFrame(time_out),pods=pd.DataFrame(pods_out),pod_usage_unique=pd.DataFrame(usage_out),events=pd.DataFrame(ev_out),failures=pd.DataFrame(fail_out),validation=pd.DataFrame(checks))

def figures(data,out):
    folder = out/'figures';folder.mkdir(exist_ok=True); colors=dict(zip(SCENARIOS,plt.rcParams['axes.prop_cycle'].by_key()['color']))
    
    def save(fig,name):
        fig.tight_layout();fig.savefig(folder/f'{name}.png',dpi=180,bbox_inches='tight');plt.close(fig)
    
    def mark(ax):
        for t in [90,180,360,420]:
            ax.axvline(t,color='0.7',ls=':',lw=.8)
        ax.set_xlim(0,480);ax.set_xticks([0,90,180,360,420,480]);ax.grid(alpha=.2);ax.set_xlabel('Tempo (s)')
    
    for app in APPS:
        title = NAMES[app]; st=data['by_stage'].query('app == @app'); ts=data['timeline'].query('app == @app'); summ=data['summary'].query('app == @app'); x=np.arange(4); w=.15
        fig,axs = plt.subplots(3,1,figsize=(9,9),sharex=True)
        
        for j,s in enumerate(SCENARIOS):
            g=st[st.scenario==s].set_index('stage').reindex(STAGES[:4]);
            for ax,col in zip(axs,['p95_ms','goodput','failure_pct']):
                ax.bar(x+(j-2)*w,g[col],w,label=LABELS[s],color=colors[s])
        
        for ax,label in zip(axs,['Latência p95 (ms)','Vazão de sucesso (req/s)','Falhas (%)']):
            ax.set_ylabel(label);ax.grid(axis='y',alpha=.2)
        axs[0].legend(ncol=5,fontsize=9);axs[-1].set_xticks(x,STAGE_LABELS[:4]);fig.suptitle(title+' — desempenho por demanda');save(fig,app+'_desempenho')
        fig,axs=plt.subplots(2,1,figsize=(9,6),sharex=True)
        
        for s in SCENARIOS:
            g=ts[ts.scenario==s];
            for ax,col in zip(axs,['cpu_m','memory_mib']):
                ax.plot(g.t_s,g[col],marker='.',ms=3,lw=1,label=LABELS[s],color=colors[s])
        
        for ax,label in zip(axs,['CPU total (m)','Memória total (MiB)']):
            ax.set_ylabel(label);mark(ax)
        axs[0].legend(ncol=5,fontsize=9);fig.suptitle(title+' — utilização observada (todos os Pods ativos com métrica)');save(fig,app+'_utilizacao')
        fig,axs=plt.subplots(2,1,figsize=(9,5.5),sharex=True)
        
        for ax,s in zip(axs,['hpa1','hpa2']):
            g=ts[ts.scenario==s];ax.step(g.t_s,g.desired_replicas,where='post',label='Desejadas');ax.step(g.t_s,g.ready_replicas,where='post',label='Prontas',ls='--');ax.set_ylim(-.1,3.4);ax.set_yticks([0,1,2,3]);ax.set_ylabel(LABELS[s]+' — réplicas');mark(ax);ax.legend(loc='upper left')
        fig.suptitle(title+' — provisionamento horizontal');save(fig,app+'_hpa')
        fig,axs=plt.subplots(2,2,figsize=(11,6.5),sharex=True)

        for j,s in enumerate(['vpa1','vpa2']):
            g=ts[ts.scenario==s];
            for i,(r,u) in enumerate([('cpu','m'),('memory','mib')]):
                ax=axs[i,j]; ax.step(g.t_s,g[f'{r}_requests_{u}'],where='post',label='Request total');ax.step(g.t_s,g[f'{r}_limits_{u}'],where='post',label='Limit total');ax.step(g.t_s,g[f'recommend_{r}_{u}'],where='post',label='Recomendação por container',ls='--'); ax.set_ylabel('CPU (m)' if i==0 else 'Memória (MiB)');mark(ax)
                if i==0: ax.set_title(LABELS[s]);ax.legend(fontsize=8)
        fig.suptitle(title+' — provisionamento vertical (recursos dos Pods)');save(fig,app+'_vpa')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',default='results/final');p.add_argument('--output',default='analysis');args=p.parse_args();out=Path(args.output);out.mkdir(parents=True,exist_ok=True);data=analyze(Source(args.input));
    for name,df in data.items():
        df.to_csv(out/f'{name}.csv',index=False)
    figures(data,out);print(data['summary'][['app','scenario','requests','failures','mean_ms','p95_ms','goodput','max_ready','vpa_evictions','resize_completed']].round(3).to_string(index=False));print(f"\nTotal: {data['summary'].requests.sum()} requisições, {data['summary'].failures.sum()} falhas; {data['validation'].samples.sum()} coletas.\nSaída: {out.resolve()}")

if __name__=='__main__':
    main()