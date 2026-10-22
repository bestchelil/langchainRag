# class Person:
#     def __init__(self, name):
#         self.name = name
#
#     def say_hello(self):
#         print(f"你好，我是{self.name}")
#
#     def add1(a: int, b: int):
#         return a + b
#
#
# p1 = Person("老闫")
# p1.say_hello()
#
#
# # 反射调用
# if getattr(p1, "say_hello"):
#     f1 = getattr(p1, "say_hello")
#
#     print(type(f1).__name__)
#     f1()
#
# # 添加一个属性
# setattr(p1, "age", 18)
# print(p1)
# print(p1.age)
#
#
# # 删除
# delattr(p1, "name")


class Cat:
    pass


def cat_sound():
    print("喵")


cat = Cat()
setattr(cat, "sound", cat_sound)
cat.sound()
