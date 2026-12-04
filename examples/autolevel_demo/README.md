# Autolevel — ensaio offline no Windows

**Dados sintéticos. Não conectar a CNC nem enviar estes arquivos para GRBL.**
O mapa de demonstração é identificado como sintético e os planos derivados são
recusados pelo preflight físico. O perfil é um exemplo com os parâmetros de
curso e velocidades conhecidos, não um dump atual verificado.

## 1. Atualizar e iniciar (PowerShell, na raiz do clone)

```powershell
git switch feature/arc-preview
git pull --ff-only origin feature/arc-preview
git log -1 --oneline
.\.venv\Scripts\python.exe -m pip install -e ".[dev,ui,serial]"
.\.venv\Scripts\python.exe -m pcb_studio
```

Se o ambiente virtual não existir, crie antes com `python -m venv .venv`.
Usar diretamente o executável do venv evita o problema de ExecutionPolicy.

## 2. Visualização e compensação

- View saved height map — OFFLINE: abrir `demo-height-map.json` desta pasta.
- Conferir 25 pontos, malha 0–40 mm nos dois eixos, rotação, elevação e Z.
- Compare original / compensated NC: abrir `demo-isolation.preview.nc`.
- Aguardar Readback passed, 1 arco expandido, erro XY <= 1 µm,
  erro Z <= 1.002 µm; visualizar o gráfico e 3D cutting paths.
- Save comment-only preview: salvar em arquivo TXT novo (não executável).

## 3. Simulação e streaming virtual

- Simulate / check XYZ: abrir `demo-machine-profile.json`.
- Informar Machine lower XYZ: `-380,-380,-50`.
- Check and simulate: deve aparecer WITHIN nominal envelope.
- Testar Play, Pause, slider e velocidades.
- Virtual GRBL stream: primeiro 254 bytes, 35 blocos, ACK delay 0.
  Start new virtual job: COMPLETE, todos os movimentos verificados, overflow 0.
- Repetir com 127/15/delay 5. Em nova execução, testar Hold/Resume.
- Em execuções separadas, testar Inject ALARM, Inject link loss e Suppress ACK.
  Falhas devem impedir retomada. Abort também deve exigir novo início.
- Opcional: Save dry-run preflight request e Save XY-only dry-run plan
  para testar exportação offline. Não usar estes arquivos na máquina:
  a marca synthetic acompanha os dois formatos.

## 4. Testes automatizados focados

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_autolevel_demo.py tests/test_grbl_dry_run.py tests/test_compensated_virtual_stream.py -q
```

## 5. Próximo ensaio de bancada (dados reais, outro dia)

Não reutilizar os dados desta pasta. Com spindle fisicamente desenergizado,
probe removido antes do homing e parada de emergência acessível, verificar
referência, fixação e folgas. Usar uma placa pequena, mapa medido da montagem
real e perfil GRBL atual. Simular e preparar um plano XY real, verificar
manualmente a posição inicial e a folga de todo o percurso, incluindo fixadores.
A etapa seguinte é o dry run XY, sem descida Z nem spindle. Não iniciar corte.
