"""Read the real Runtime event stream; counters are observation-window counts."""
import json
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
                state={'key':key,'offset':0,'pending':b'','launchAccepted':0,'syncCompleted':0,'moduleLoads':0,'lastEvent':None}
                self.sources[str(path)]=state
            with path.open('rb') as stream:
                stream.seek(state['offset']);data=state['pending']+stream.read();state['offset']=stream.tell()
            lines=data.split(b'\n');state['pending']=lines.pop()
            for line in lines:
                if b'DEMO_SERVER_EVENT ' not in line:continue
                event=json.loads(line.split(b'DEMO_SERVER_EVENT ',1)[1])
                if event.get('accepted') is True:
                    field={'native_launch':'launchAccepted','native_sync':'syncCompleted','module_load':'moduleLoads'}.get(event.get('event'))
                    if field:state[field]+=1
                state['lastEvent']=event
            return {k:state[k] for k in ('launchAccepted','syncCompleted','moduleLoads','lastEvent')}|{'state':'Observed','source':str(path),'scope':'events recorded since this source started; native launch accepted is separate from synchronization completed'}
        except (OSError,ValueError) as error:return {'state':'Unknown','reason':str(error),'source':str(path)}
