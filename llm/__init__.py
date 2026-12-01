"""StockX LLM 集成模块

支持通过 base_url + api_key 方式接入任何 OpenAI 兼容 API:
  - OpenAI (GPT-4o, GPT-4o-mini, ...)
  - DeepSeek (deepseek-chat, deepseek-reasoner)
  - 通义千问 (Qwen-Max, Qwen-Plus, ...)
  - 智谱 (GLM-4, GLM-4-Flash, ...)
  - 本地模型 (Ollama, vLLM, LocalAI, ...)

配置方式:
  1. 环境变量: LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
  2. 配置文件: data/llm_config.json
  3. 代码直接传参
"""