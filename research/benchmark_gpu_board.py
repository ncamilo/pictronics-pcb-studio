"""Synthetic layered GPU scene including actual visible CAM paths."""
from dataclasses import replace
from pathlib import Path
import sys
from benchmark_board_render import fixture
from pcb_studio.domain.pcb import Drill,DrillLayer,Slot
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.presentation.gpu_board import write_board

project,cam=fixture(1000000)
project=replace(project,drills=(DrillLayer("synthetic",(Drill((8.,3.),1.),),
                                          (Slot((10.,7.),(12.,7.),0.6),)),))
cam["stages"].extend([dict(operation="drill",paths=(((8.,3.),),)),
                      dict(operation="mill_slot",paths=(((10.,7.),(12.,7.)),)),
                      dict(operation="cutout_external",paths=tuple(
                          ((b.exterior[0][0]-1,b.exterior[0][1]-1),
                           (b.exterior[1][0]+1,b.exterior[1][1]-1),
                           (b.exterior[2][0]+1,b.exterior[2][1]+1)) for b in project.outline.boards))])
cam["tab_gaps"]=[((1.,-1.),(3.,-1.))]
write_board(Path(sys.argv[1]),project,cam,WorkFrame())
