"""Small native rendering probe, launched only in a separate process."""
import json
from statistics import median
from time import perf_counter
import numpy as np
from pcb_studio.presentation.gpu_board import Batch,make_board_canvas

def main():
    # 100k vertices in independent 1000-point polylines.
    n=100_000
    x=np.tile(np.linspace(-5,5,1000),100)
    y=np.repeat(np.linspace(-5,5,100),1000)+0.02*np.sin(x*20)
    pos=np.column_stack((x,y)).astype(np.float32)
    starts=np.arange(n-1,dtype=np.uint32)
    starts=starts[(starts+1)%1000!=0]
    edges=np.column_stack((starts,starts+1))
    canvas,_,_,_=make_board_canvas([Batch("isolation",pos,edges)],np.zeros(2),optimize=False)
    try:
        from vispy import app
        app.process_events()
        image=canvas.render()
        rgb=image[:,:,:3].astype(np.int16)
        if not np.any((rgb[:,:,1]-rgb[:,:,0]>60)&(rgb[:,:,1]-rgb[:,:,2]>20)):
            raise RuntimeError("Graphics probe did not draw isolation lines")
        times=[]
        for _ in range(3):
            t=perf_counter()
            canvas.render()
            times.append(perf_counter()-t)
        canvas.set_current()
        from vispy.gloo import gl
        def info(token):
            value=gl.glGetParameter(token)
            return value.decode(errors="replace") if isinstance(value,bytes) else str(value)
        print("GRAPHICS PROBE "+json.dumps(dict(version=info(gl.GL_VERSION),
              renderer=info(gl.GL_RENDERER),vendor=info(gl.GL_VENDOR),
              capture_seconds=median(times))),flush=True)
    finally:
        canvas.close()

if __name__=="__main__":
    main()
