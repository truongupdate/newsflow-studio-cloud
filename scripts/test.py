import os
from openai import OpenAI

client = OpenAI(
    api_key="sk-sk-xapikey-fih9uk-29bb2e7f",
    base_url="https://api.x-apikey.com/v1",
)
response = client.chat.completions.create(
    model="deepseek-v4-pro-0813",
    messages=[{"role": "user", "content": "Xin chào"}],
)
print(response.choices[0].message.content) 