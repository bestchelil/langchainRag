import asyncio

from backend.app.config import get_settings
from backend.app.services.model_factory import create_model, invoke_text


async def main():
    model = create_model(temperature=0.7, settings=get_settings())
    result = await invoke_text(model, "你是什么模型")
    print(result[0])
    print(result[1])


if __name__ =='__main__':
    asyncio.run(main())
