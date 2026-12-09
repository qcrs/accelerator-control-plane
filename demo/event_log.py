"""Read the real Runtime event stream; counters are observation-window counts."""
import json
import time
from pathlib import Path


class EventLog:
    def __init__(self):self.sources={}

    def read(self,path):
        if not path:return {'state':'Unknown','reason':'native event log source not configured'}
        path=Path(path)
        try:
            stat=path.stat();key=(stat.st_dev,stat.st_ino)
            state=self.sources.get(str(path))
            if state is None or state['key']!=key or stat.st_size<state['offset']:
                start=max(0,stat.st_size-1024*1024)
                state={'key':key,'offset':start,'pending':b'','launchAccepted':0,'syncCompleted':0,'moduleLoads':0,'lastEvent':None,
                       'windowStart':time.time(),'baseline':None,'truncatedHistory':start>0,'parseErrors':0,'skipFirst':start>0}
                self.sources[str(path)]=state
            with path.open('rb') as stream:
                stream.seek(state['offset']);data=state['pending']+stream.read();state['offset']=stream.tell()
            lines=data.split(b'\n');state['pending']=lines.pop()
            if state.pop('skipFirst',False) and lines:lines=lines[1:]
            for line in lines:
                if b'DEMO_SERVER_EVENT ' not in line:continue
                try:event=json.loads(line.split(b'DEMO_SERVER_EVENT ',1)[1])
                except ValueError:state['parseErrors']+=1;continue
                if event.get('accepted') is True:
                    field={'native_launch':'launchAccepted','native_sync':'syncCompleted','module_load':'moduleLoads'}.get(event.get('event'))
                    if field:state[field]+=1
                state['lastEvent']=event
            if state['baseline'] is None:state['baseline']=(state['launchAccepted'],state['syncCompleted'])
            return {k:state[k] for k in ('launchAccepted','syncCompleted','moduleLoads','lastEvent','windowStart','truncatedHistory','parseErrors')}|{
                'windowLaunchAccepted':state['launchAccepted']-state['baseline'][0],
                'windowSyncCompleted':state['syncCompleted']-state['baseline'][1],
                'state':'Unknown' if state['parseErrors'] else 'Observed','source':str(path),'reason':str(state['parseErrors'])+' malformed event lines' if state['parseErrors'] else '',
                'scope':'aggregate log tail history (max 1MiB initial); window deltas since observer attached / rotation; launch accepted is separate from sync completed; session identity Unknown'}
        except (OSError,ValueError) as error:return {'state':'Unknown','reason':str(error),'source':str(path)}
