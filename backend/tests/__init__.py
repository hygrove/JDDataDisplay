# 整站登录门绕过**不要**放这里：`python -m unittest discover -s tests` 用 `test_xxx`
# 模块名导入（不带 tests 前缀），本文件的模块级代码不会执行。绕过请用各测试模块的
# setUpModule() + mock.patch.dict 把 JD_AUTH_CONFIG_FILE 指向读不出内容的临时目录
#（范式见 test_chat_api.py 的 `_LOGIN_BYPASS`）。
