"""로컬 훈련장: 모델 저장소와 훈련장 방. 학습 프로그램(파이썬)이 가져다 쓰는 라이브러리다. 설명은 client/training/README.md.

    from client.training import ModelStore, TrainingGround

    store = ModelStore()                                  # 사용자 설정 폴더의 models/
    model = store.create("내 모델")
    ground = TrainingGround(store, [model.id], bots=("stander",))
    obs = ground.reset()
    obs, done, info = ground.step(action)                 # 판이 끝나면(done) 모델의 세대가 오르고 훈련 데이터가 로컬에 저장된다
"""
from .ground import TrainingGround
from .store import Episode, EpisodeInfo, Model, ModelStore, StoreError, Upload, UploadPlan, UploadProblem, default_root

__all__ = ["TrainingGround", "ModelStore", "Model", "Episode", "EpisodeInfo", "StoreError", "Upload", "UploadPlan", "UploadProblem",
           "default_root"]
