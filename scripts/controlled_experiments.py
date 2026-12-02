"""Train models only from the active raw-to-model baseline's prepared inputs.

Completed trials may be read again inside that same run. Historical data,
selections, checkpoints and scores are never input to a new baseline.
"""
from pathlib import Path
from copy import deepcopy
import gc,hashlib,json,os,platform,random,time
import joblib,numpy as np,pandas as pd,torch,sklearn
from torch import nn
from sklearn.ensemble import IsolationForest
from sklearn.metrics import roc_auc_score,average_precision_score
from ae_training import make_model
from experiment_paths import trial_folder
from baseline_run import (active_run_root, assert_output_in_active_run,
                          baseline_run_id, frozen_preparation, initial_configs)

ROOT=Path(__file__).resolve().parents[1]
OUT=None


def current_output():
    global OUT
    if OUT is None:
        OUT=active_run_root(ROOT)/'experiments'
    OUT=assert_output_in_active_run(OUT,ROOT)
    OUT.mkdir(parents=True,exist_ok=True)
    expected=frozen_preparation(ROOT)
    saved=OUT/'frozen_preparation.json'
    if not saved.is_file() or json.loads(saved.read_text(encoding='utf-8'))!=expected:
        raise RuntimeError('Trainer inputs are not the active fresh baseline preparation.')
    return OUT

def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8');temp.replace(path)

def progress(**kw):
    current_output()
    write(OUT/'progress.json',dict(updated=time.time(),**kw))

def digest(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def register_protocol():
    current_output()
    if_base=initial_configs()['IF']
    anchor=dict(if_base,n_estimators=300,max_samples=8192,max_features=0.5)
    if_trials=[dict(name='IF_default',group='initial',config=if_base)]
    for field,values in [('n_estimators',[100,300,500]),('max_samples',[256,2048,8192,16384]),('max_features',[0.5,0.75,1.0])]:
        for v in values:if_trials.append(dict(name=f'IF_{field}_{v}',group=field,config=dict(anchor,**{field:v})))
    ae_base=initial_configs()['AE']
    ae_anchor=dict(ae_base,batch_size=512,max_epochs=100)
    ae_trials=[dict(name='AE_initial',group='initial',config=ae_base)]
    for field,values in [('batch_size',[256,512,4096]),('latent',[4,8,16]),('learning_rate',[0.0003,0.001,0.003])]:
        for v in values:
            cfg=dict(ae_anchor)
            if field=='latent':cfg['hidden_dims']=[64,32,v,32,64]
            else:cfg[field]=v
            ae_trials.append(dict(name=f'AE_{field}_{v}',group=field,config=cfg))
    protocol=dict(version='2.0',baseline_run_id=baseline_run_id(ROOT),historical_reuse_allowed=False,
        implementation_sha256=digest(__file__),registered_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
        source_preparation=json.loads((OUT/'frozen_preparation.json').read_text(encoding='utf-8')),
        target_fpr=0.01,threshold_method='higher',attack_rule='score > threshold',
        selection=dict(dataset='B',partition='development_all',proxy_threshold_partition='development_benign',
            rank=['maximum macro attack recall across classes present on development','maximum binary F1','lexicographic canonical config for ties'],
            attack_labels_used_for_hyperparameter_selection=True,attack_labels_used_for_model_fit=False,
            calibration_used_for_selection=False,test_used_for_selection=False),
        if_trials=if_trials,ae_trials=ae_trials,matched_ab=True,extra_seeds=[7,2026],
        uncertainty=dict(method='paired bootstrap of complete TEST minutes',replicates=2000,seed=20261108),
        limitation='Historical TEST has previously been inspected. All current TEST results are exploratory.',
        machine=dict(platform=platform.platform(),processor=platform.processor(),python=platform.python_version(),
                     numpy=np.__version__,sklearn=sklearn.__version__,torch=torch.__version__,cpu_threads=4))
    p=OUT/'protocol.json'
    if p.exists():
        saved=json.loads(p.read_text(encoding='utf-8'))
        for key in ['implementation_sha256','source_preparation','target_fpr','selection','if_trials','ae_trials','extra_seeds','uncertainty']:
            assert saved[key]==protocol[key],f'Protocol changed: {key}'
        return saved
    write(p,protocol);return protocol

def data(family,variant,final=False):
    current_output()
    if family not in {'IF','AE'} or variant not in {'A','B'}:
        raise ValueError('Unknown model family or feature variant.')
    frozen=frozen_preparation(ROOT)
    kind='if' if family=='IF' else 'ae';folder=(ROOT/frozen[f'{kind}_data_path']).resolve()
    assert digest(folder/'manifest.json')==frozen[f'{kind}_manifest_sha256']
    m=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    result=dict(X=np.load(folder/f'X_{variant}.npy',mmap_mode='r'),y=np.load(folder/'is_attack.npy',mmap_mode='r'),
        labels=np.load(folder/'label_codes.npy',mmap_mode='r'),row_ids=np.load(folder/'row_ids.npy',mmap_mode='r'),
        manifest=m,features=m[f'features_{variant}'],folder=str(folder),family=family,variant=variant)
    with np.load(folder/'split_positions.npz') as s:
        result['train']=s['train_benign'];result['dev']=s['development_all'];result['dev_benign']=s['development_benign']
        if final:result['calibration']=s['calibration_benign'];result['test']=s['test_all']
    assert np.all(result['y'][result['train']]==0)
    return result

def score(model,d,idx,batch=16384):
    values=np.empty(len(idx),dtype=np.float64)
    if d['family']=='AE':model.eval()
    with torch.inference_mode():
        for start in range(0,len(idx),batch):
            x=np.asarray(d['X'][idx[start:start+batch]])
            if d['family']=='IF':s=-model.score_samples(x)
            else:
                tx=torch.from_numpy(x);s=(model(tx)-tx).square().mean(1).numpy()
            values[start:start+len(x)]=s
    assert np.isfinite(values).all();return values

def metrics(y,s,threshold,labels,label_names):
    pred=s>threshold;positive=y==1;negative=~positive
    tp=int((pred&positive).sum());fp=int((pred&negative).sum());fn=int((~pred&positive).sum());tn=int((~pred&negative).sum())
    per=[]
    for code,name in enumerate(label_names):
        if code==0:continue
        mask=labels==code;n=int(mask.sum());hit=int(pred[mask].sum())
        per.append(dict(attack_type=name,support=n,detected=hit,missed=n-hit,recall=hit/n if n else None))
    result=dict(precision=tp/(tp+fp) if tp+fp else 0,recall=tp/(tp+fn) if tp+fn else 0,
        f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0,fpr=fp/(fp+tn),tp=tp,fp=fp,fn=fn,tn=tn,
        macro_attack_recall=float(np.mean([p['recall'] for p in per if p['support']])),
        roc_auc=float(roc_auc_score(y,s)),average_precision=float(average_precision_score(y,s)))
    return result,per,pred

def fit_ae(d,cfg,folder):
    random.seed(cfg['seed']);np.random.seed(cfg['seed']);torch.manual_seed(cfg['seed'])
    torch.set_num_threads(cfg['cpu_threads']);torch.use_deterministic_algorithms(True)
    x=torch.from_numpy(np.asarray(d['X'][d['train']]))
    model=make_model(x.shape[1],cfg)
    optimizer=torch.optim.Adam(model.parameters(),lr=cfg['learning_rate'],weight_decay=cfg['weight_decay'])
    criterion=nn.MSELoss();generator=torch.Generator().manual_seed(cfg['seed'])
    best=float('inf');stale=0;history=[];started=time.perf_counter();best_epoch=0
    for epoch in range(1,cfg['max_epochs']+1):
        model.train();order=torch.randperm(len(x),generator=generator);total=0.0
        for start in range(0,len(x),cfg['batch_size']):
            batch=x[order[start:start+cfg['batch_size']]];optimizer.zero_grad(set_to_none=True)
            loss=criterion(model(batch),batch)
            if not torch.isfinite(loss):raise FloatingPointError('Nonfinite training loss')
            loss.backward();optimizer.step();total+=loss.item()*len(batch)
        dev=float(score(model,d,d['dev_benign']).mean())
        if dev<best-cfg['min_delta']:best=dev;best_epoch=epoch;best_state=deepcopy(model.state_dict());stale=0
        else:stale+=1
        history.append(dict(epoch=epoch,train_mse=total/len(x),development_mse=dev,best_epoch=best_epoch,elapsed_seconds=time.perf_counter()-started))
        pd.DataFrame(history).to_csv(folder/'training_history.csv',index=False)
        progress(stage='training',family='AE',trial=folder.name,epoch=epoch,max_epochs=cfg['max_epochs'],best_epoch=best_epoch)
        if epoch==1 or epoch%5==0:print(folder.name,'epoch',epoch,'dev_mse',round(dev,6),flush=True)
        if stale>=cfg['patience']:break
    model.load_state_dict(best_state)
    return model,dict(best_epoch=best_epoch,epochs_completed=len(history),best_development_mse=best,fit_seconds=time.perf_counter()-started)

def train_trial(family,variant,cfg):
    current_output()
    d=data(family,variant)
    identity=dict(family=family,variant=variant,config=cfg,preparation_id=d['manifest']['preparation_id'],
                  protocol=digest(OUT/'protocol.json'),baseline_run_id=baseline_run_id(ROOT))
    key=family+'_'+variant+'_'+hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:12]
    folder=trial_folder(OUT,key,identity);folder.mkdir(parents=True,exist_ok=True)
    if (folder/'trial.json').exists():
        saved=json.loads((folder/'trial.json').read_text(encoding='utf-8'))
        if saved.get('status')!='complete' or any(saved.get(k)!=v for k,v in identity.items()):
            raise RuntimeError('Refusing a checkpoint from another baseline/configuration.')
        model_file=folder/('model.joblib' if family=='IF' else 'model.pt')
        if saved.get('checkpoint_sha256')!=digest(model_file):
            raise RuntimeError('Current baseline checkpoint changed.')
        return saved
    write(folder/'planned.json',identity);progress(stage='training',family=family,trial=key)
    print('TRAIN',key,json.dumps(cfg),flush=True)
    started=time.perf_counter()
    if family=='IF':
        model=IsolationForest(**cfg).fit(d['X'][d['train']]);training=dict(fit_seconds=time.perf_counter()-started)
        joblib.dump(model,folder/'model.joblib',compress=3)
    else:
        model,training=fit_ae(d,cfg,folder)
        torch.save(dict(state_dict=model.state_dict(),config=cfg,n_features=len(d['features']),
                        baseline_run_id=identity['baseline_run_id'],preparation_id=identity['preparation_id']),folder/'model.pt')
    started=time.perf_counter();s=score(model,d,d['dev']);score_seconds=time.perf_counter()-started
    y=d['y'][d['dev']];labels=d['labels'][d['dev']]
    proxy=float(np.quantile(s[y==0],0.99,method='higher'))
    mm,per,pred=metrics(y,s,proxy,labels,d['manifest']['original_labels']);assert mm['fpr']<=.01+1e-12
    np.savez_compressed(folder/'development_scores.npz',row_position=d['dev'],score=s)
    result=dict(status='complete',key=key,**identity,origin='trained_in_baseline',
        checkpoint_sha256=digest(folder/('model.joblib' if family=='IF' else 'model.pt')),
        training=training,development=mm,proxy_threshold=proxy,
        development_score_seconds=score_seconds,features=d['features'],n_features=len(d['features']))
    pd.DataFrame(per).to_csv(folder/'development_recall_by_attack.csv',index=False)
    write(folder/'trial.json',result)
    print('DEV RESULT',key,mm,flush=True)
    del model,d;gc.collect();return result

def selection_rank(trial):
    m=trial['development']
    return (-m['macro_attack_recall'],-m['f1'],json.dumps(trial['config'],sort_keys=True))

def run_development():
    protocol=register_protocol();records=[];chosen={}
    for family,field in [('IF','if_trials'),('AE','ae_trials')]:
        candidates=[]
        for planned in protocol[field]:
            trial=train_trial(family,'B',planned['config']);candidates.append(trial)
            records.append(dict(family=family,name=planned['name'],group=planned['group'],key=trial['key'],
                config=json.dumps(planned['config']),**trial['development'],**trial['training']))
            pd.DataFrame(records).to_csv(OUT/'development_sweep.csv',index=False)
        # Repeated anchor points in different one-factor groups are intentional.
        unique={x['key']:x for x in candidates};best=min(unique.values(),key=selection_rank)
        chosen[family]=dict(initial_key=candidates[0]['key'],initial_config=candidates[0]['config'],
            selected_key=best['key'],selected_config=best['config'],development=best['development'])
        write(OUT/'selection_in_progress.json',chosen)
    # Freeze final tasks before seeing Calibration/Test scores.
    tasks=[]
    for family in ['IF','AE']:
        for variant in ['A','B']:
            for condition in ['initial','selected']:
                tasks.append(dict(family=family,variant=variant,condition=condition,seed=42,config=chosen[family][condition+'_config']))
        for seed in protocol['extra_seeds']:
            cfg=dict(chosen[family]['selected_config']);cfg['random_state' if family=='IF' else 'seed']=seed
            tasks.append(dict(family=family,variant='B',condition='selected_seed',seed=seed,config=cfg))
    locked=dict(protocol_sha256=digest(OUT/'protocol.json'),chosen=chosen,tasks=tasks,
                selected_using='DEVELOPMENT only; class-macro attack recall at proxy FPR<=1%',historical_test_previously_inspected=True)
    write(OUT/'selection_locked.json',locked)
    progress(stage='development_complete',selection_locked_sha256=digest(OUT/'selection_locked.json'))
    print('SELECTION LOCKED',chosen,flush=True);return locked

def load_model(trial):
    current_output()
    if trial.get('baseline_run_id')!=baseline_run_id(ROOT):
        raise RuntimeError('Refusing to load a model from another baseline.')
    folder=trial_folder(OUT,trial['key'])
    if digest(folder/('model.joblib' if trial['family']=='IF' else 'model.pt'))!=trial['checkpoint_sha256']:
        raise RuntimeError('Baseline model checksum changed.')
    if trial['family']=='IF':return joblib.load(folder/'model.joblib')
    checkpoint=torch.load(folder/'model.pt',map_location='cpu',weights_only=True)
    model=make_model(checkpoint['n_features'],checkpoint['config']);model.load_state_dict(checkpoint['state_dict']);return model

def run_final():
    locked=json.loads((OUT/'selection_locked.json').read_text(encoding='utf-8'))
    assert locked['protocol_sha256']==digest(OUT/'protocol.json')
    lock_hash=digest(OUT/'selection_locked.json');records=[]
    # Complete all prescribed fits, with configuration choices already locked,
    # before the first Calibration/Test score is computed in this experiment.
    for task in locked['tasks']:train_trial(task['family'],task['variant'],task['config'])
    for task in locked['tasks']:
        trial=train_trial(task['family'],task['variant'],task['config']);folder=trial_folder(OUT,trial['key'])
        if (folder/'test_result.json').exists():result=json.loads((folder/'test_result.json').read_text(encoding='utf-8'))
        else:
            d=data(task['family'],task['variant'],final=True);model=load_model(trial)
            cs=score(model,d,d['calibration']);threshold=float(np.quantile(cs,.99,method='higher'))
            calibration_fpr=float(np.mean(cs>threshold));assert calibration_fpr<=.01+1e-12
            started=time.perf_counter();s=score(model,d,d['test']);seconds=time.perf_counter()-started
            mm,per,pred=metrics(d['y'][d['test']],s,threshold,d['labels'][d['test']],d['manifest']['original_labels'])
            np.savez_compressed(folder/'test_predictions.npz',row_position=d['test'],Row_ID=d['row_ids'][d['test']],
                is_attack=d['y'][d['test']],label_code=d['labels'][d['test']],score=s,predicted_attack=pred)
            np.savez_compressed(folder/'calibration_scores.npz',row_position=d['calibration'],score=cs)
            pd.DataFrame(per).to_csv(folder/'test_recall_by_attack.csv',index=False)
            result=dict(**mm,threshold=threshold,calibration_fpr=calibration_fpr,target_fpr=.01,
                test_score_seconds=seconds,test_rows=len(s),selection_locked_sha256=lock_hash,**trial['training'])
            write(folder/'test_result.json',result);del model,d;gc.collect()
        records.append(dict(family=task['family'],variant=task['variant'],condition=task['condition'],seed=task['seed'],
            key=trial['key'],n_features=trial['n_features'],config=json.dumps(task['config']),**result))
        pd.DataFrame(records).to_csv(OUT/'final_results.csv',index=False)
        progress(stage='final_evaluation',completed=len(records),total=len(locked['tasks']),last_trial=trial['key'])
        print('TEST RESULT',task['family'],task['variant'],task['condition'],task['seed'],result,flush=True)
    assert lock_hash==digest(OUT/'selection_locked.json')
    progress(stage='experiments_complete',completed=len(records));return pd.DataFrame(records)
